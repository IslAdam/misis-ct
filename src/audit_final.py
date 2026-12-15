#!/usr/bin/env python3
"""Independent consistency audit of the frozen experiment outputs."""
from pathlib import Path
import json
import platform
import sys

import networkx as nx
import numpy as np
import pandas as pd
import scipy
import matplotlib

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
CFG = json.loads((ROOT / "config" / "experiment.json").read_text(encoding="utf-8"))
DF = pd.read_csv(DATA / "results_per_lookup.csv")
SUMMARY = pd.read_csv(DATA / "summary_metrics.csv")
TS = pd.read_csv(DATA / "timeseries_by_minute.csv")
VALID = json.loads((DATA / "validation_report.json").read_text(encoding="utf-8"))

checks = {}
checks["row_total_109800"] = len(DF) == 109800
checks["each_scenario_algorithm_has_18300"] = bool(
    DF.groupby(["scenario", "algorithm"]).size().eq(18300).all()
)
checks["query_ids_unique_within_pair"] = not DF.duplicated(["scenario", "algorithm", "query_id"]).any()
checks["all_sources_active"] = bool(DF.source_active.eq(1).all())
checks["all_replica_counts_in_range"] = bool(DF.available_replicas_count.between(0, 3).all())
checks["all_failures_when_zero_replicas"] = bool(
    (DF.loc[DF.success.eq(0), "available_replicas_count"].eq(0)).all()
)
checks["paired_query_inputs_and_outcomes_identical"] = True
for scenario, group in DF.groupby("scenario"):
    a = group[group.algorithm.eq("Kademlia")].sort_values("query_id").reset_index(drop=True)
    b = group[group.algorithm.eq("Ping-pong")].sort_values("query_id").reset_index(drop=True)
    same = ["query_id", "time_min", "source", "key_hex", "replicas", "available_replicas_count"]
    checks["paired_query_inputs_and_outcomes_identical"] &= bool(
        all(a[c].equals(b[c]) for c in same) and a.success.equals(b.success)
    )

checks["Kademlia_messages_equal_RPC_count"] = bool(
    (DF.loc[DF.algorithm.eq("Kademlia"), "messages"] ==
     DF.loc[DF.algorithm.eq("Kademlia"), "rpc_requests"] +
     DF.loc[DF.algorithm.eq("Kademlia"), "rpc_responses"]).all()
)
checks["Kademlia_physical_transmissions_cover_protocol_messages"] = bool(
    (DF.loc[DF.algorithm.eq("Kademlia"), "physical_hop_transmissions"] >=
     DF.loc[DF.algorithm.eq("Kademlia"), "messages"]).all()
)
checks["Ping_physical_transmissions_equal_edge_messages"] = bool(
    (DF.loc[DF.algorithm.eq("Ping-pong"), "physical_hop_transmissions"] ==
     DF.loc[DF.algorithm.eq("Ping-pong"), "messages"]).all()
)
checks["max_parallel_not_above_alpha"] = int(DF.loc[DF.algorithm.eq("Kademlia"), "max_parallel"].max()) <= 3
checks["FIND_NODE_response_not_above_k"] = int(DF.loc[DF.algorithm.eq("Kademlia"), "max_reply_contacts"].max()) <= 20
checks["successful_queries_have_finite_latency_and_hops"] = bool(
    np.isfinite(DF.loc[DF.success.eq(1), "latency_ms"]).all() and
    np.isfinite(DF.loc[DF.success.eq(1), "hops"]).all()
)

# Recompute the headline summary statistics independently from raw per-lookup rows.
stats_ok = True
for (scenario, algorithm), g in DF.groupby(["scenario", "algorithm"]):
    s = SUMMARY[(SUMMARY.scenario.eq(scenario)) & (SUMMARY.algorithm.eq(algorithm))].iloc[0]
    success = g[g.success.eq(1)]
    expected = {
        "queries": len(g),
        "successful": int(g.success.sum()),
        "success_rate_percent": float(g.success.mean() * 100),
    }
    for name, value in expected.items():
        if abs(float(s[name]) - float(value)) > 1e-8:
            stats_ok = False
    for col, base in [("hops", "hops"), ("latency_ms", "latency_ms"),
                      ("messages", "messages_per_lookup"),
                      ("physical_hop_transmissions", "physical_hop_transmissions")]:
        vals = success[col].astype(float)
        if abs(float(s[f"{base}.mean"]) - float(vals.mean())) > 1e-8:
            stats_ok = False
        if abs(float(s[f"{base}.std"]) - float(vals.std(ddof=1))) > 1e-8:
            stats_ok = False
checks["summary_recomputed_from_raw_rows"] = stats_ok

# Underlay and ID assignment export audit.
ids = pd.read_csv(DATA / "node_ids.csv")
edges = pd.read_csv(DATA / "underlay_edges.csv")
checks["unique_1400_node_ids"] = len(ids) == 1400 and ids.node_id_hex.nunique() == 1400
G = nx.Graph()
G.add_nodes_from(range(1400))
G.add_edges_from(edges[["node_u", "node_v"]].itertuples(index=False, name=None))
checks["exported_graph_connected_1400_nodes_5600_edges"] = G.number_of_nodes() == 1400 and G.number_of_edges() == 5600 and nx.is_connected(G)
idx = ids.set_index("node_index").node_id_hex.to_dict()
edge_gap, xor_bucket = [], []
for u, v in edges.itertuples(index=False, name=None):
    edge_gap.append(abs(int(u) - int(v)))
    xor_bucket.append((int(idx[int(u)], 16) ^ int(idx[int(v)], 16)).bit_length() - 1)
r = float(np.corrcoef(edge_gap, xor_bucket)[0, 1])
checks["ID_physical_index_correlation_small"] = abs(r) < 0.1

mass_nodes = pd.read_csv(DATA / "mass_failure_nodes.csv")
checks["112_permanent_mass_departures"] = len(mass_nodes) == 112 and mass_nodes.node_index.nunique() == 112
mass = DF[DF.scenario.eq("mass_failure")]
checks["mass_failure_is_exactly_at_minute_30"] = bool(
    (mass.loc[mass.time_min.lt(30), "active_node_count"].eq(1400).all()) and
    (mass.loc[mass.time_min.ge(30), "active_node_count"].eq(1288).all())
)
checks["no_departed_node_sources_after_mass_failure"] = not bool(
    set(mass.loc[mass.time_min.ge(30), "source"].unique()) & set(mass_nodes.node_index)
)

# Recovery semantics: service does not cross the 95% threshold; routing-state
# freshness remains below its 95%-of-baseline threshold through minute 59.
post = TS[(TS.scenario.eq("mass_failure")) & (TS.minute.ge(30))]
checks["service_recovery_not_required"] = bool((post.success_rate_percent >= 95).all())
route = post[post.algorithm.eq("Kademlia")].routing_table_live_fraction_mean
checks["routing_state_recovery_right_censored_over_30m"] = bool((route < 0.95).all())

checks["primary_validation_report_consistent"] = bool(
    VALID.get("rows_total") == len(DF) and
    VALID.get("paired_success_outcomes_identical") is True and
    VALID.get("find_reply_respects_k") is True and
    VALID.get("alpha_limit_respected") is True
)

versions = {
    "python": platform.python_version(),
    "platform": platform.platform(),
    "numpy": np.__version__,
    "pandas": pd.__version__,
    "scipy": scipy.__version__,
    "networkx": nx.__version__,
    "matplotlib": matplotlib.__version__,
}
(ROOT / "data" / "software_versions.json").write_text(
    json.dumps(versions, ensure_ascii=False, indent=2), encoding="utf-8"
)
report = {
    "checks": checks,
    "all_checks_passed": bool(all(checks.values())),
    "rows": int(len(DF)),
    "pearson_id_topology_diagnostic": r,
    "physical_transmission_reduction_factors": {
        scenario: float(
            SUMMARY[(SUMMARY.scenario.eq(scenario)) & (SUMMARY.algorithm.eq("Ping-pong"))]["physical_hop_transmissions.mean"].iloc[0] /
            SUMMARY[(SUMMARY.scenario.eq(scenario)) & (SUMMARY.algorithm.eq("Kademlia"))]["physical_hop_transmissions.mean"].iloc[0]
        )
        for scenario in ["stable", "churn", "mass_failure"]
    },
    "software_versions": versions,
}
(DATA / "independent_audit.json").write_text(
    json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
)
print(json.dumps(report, ensure_ascii=False, indent=2))
if not report["all_checks_passed"]:
    sys.exit(1)
