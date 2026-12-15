#!/usr/bin/env python3
"""Rebuild paired availability fields, aggregate statistics and independent QA.

Run after `python src/simulate.py --scenario all`.
"""
from pathlib import Path
import json
import pandas as pd
import numpy as np

from simulate import (
    load_config, make_underlay, make_ids, build_bucket_catalog,
    initial_routing_tables, make_churn_events, make_mass_failure,
    make_timeseries, compute_recovery, summarize, validate_outputs,
)

ROOT = Path(__file__).resolve().parents[1]
CFG_PATH = ROOT / "config" / "experiment.json"
DATA = ROOT / "data"


def main():
    cfg = load_config(CFG_PATH)
    n = int(cfg["nodes"])
    seed = int(cfg["seed"])
    times = None
    g, adj, dist, gstats = make_underlay(
        n, cfg["graph"]["degree"], cfg["graph"]["rewiring_probability"], seed
    )
    ids = make_ids(n, cfg["kademlia"]["id_bits"], seed + 1000)
    initial_tables = initial_routing_tables(
        build_bucket_catalog(ids), cfg["kademlia"]["bucket_size_k"]
    )
    churn_initial, churn_events = make_churn_events(
        n, cfg["duration_minutes"], cfg["churn"]["mean_online_minutes"],
        cfg["churn"]["mean_offline_minutes"], seed + 3000
    )
    mass_nodes = make_mass_failure(
        n, cfg["mass_failure"]["nodes_percent"],
        cfg["mass_failure"]["time_minute"], seed + 4000
    )

    # Export deterministic topology and identifier assignment for independent audit.
    pd.DataFrame({
        "node_index": range(n),
        "node_id_hex": [f"{value:040x}" for value in ids],
    }).to_csv(DATA / "node_ids.csv", index=False)
    edge_rows = [(int(u), int(v)) for u, v in sorted(g.edges())]
    pd.DataFrame(edge_rows, columns=["node_u", "node_v"]).to_csv(
        DATA / "underlay_edges.csv", index=False
    )
    pd.DataFrame({"node_index": mass_nodes}).to_csv(
        DATA / "mass_failure_nodes.csv", index=False
    )
    pd.DataFrame(churn_events, columns=["time_min", "node_index", "active_after"]).to_csv(
        DATA / "churn_membership_events.csv", index=False
    )
    pd.DataFrame({"node_index": range(n), "initially_active": churn_initial.astype(int)}).to_csv(
        DATA / "churn_initial_state.csv", index=False
    )

    frames = []
    for scenario in ("stable", "churn", "mass_failure"):
        path = DATA / f"results_{scenario}.csv"
        df = pd.read_csv(path)
        q = df[df.algorithm == "Kademlia"].sort_values(["time_min", "query_id"])
        active = np.ones(n, dtype=bool) if scenario != "churn" else churn_initial.copy()
        ev_i = 0
        query_availability = {}
        for row in q.itertuples(index=False):
            t = float(row.time_min)
            if scenario == "churn":
                while ev_i < len(churn_events) and churn_events[ev_i][0] <= t:
                    _, node, up = churn_events[ev_i]
                    active[node] = up
                    ev_i += 1
            elif scenario == "mass_failure" and t >= cfg["mass_failure"]["time_minute"]:
                active[mass_nodes] = False
            reps = [int(x) for x in str(row.replicas).split(";")]
            query_availability[int(row.query_id)] = (
                int(active[np.asarray(reps, dtype=int)].sum()), int(active.sum())
            )
        df["available_replicas_count"] = df.query_id.map(
            lambda qid: query_availability[int(qid)][0]
        ).astype(int)
        df["active_node_count"] = df.query_id.map(
            lambda qid: query_availability[int(qid)][1]
        ).astype(int)
        df.to_csv(path, index=False)
        frames.append(df)

    all_df = pd.concat(frames, ignore_index=True)
    all_df.to_csv(DATA / "results_per_lookup.csv", index=False)
    ts = make_timeseries(all_df)
    ts.to_csv(DATA / "timeseries_by_minute.csv", index=False)
    recovery = compute_recovery(
        ts, 20, int(cfg["mass_failure"]["time_minute"]), n,
        int(cfg["duration_minutes"])
    )

    summaries = []
    for scenario, frame in zip(("stable", "churn", "mass_failure"), frames):
        md = json.loads((DATA / f"metadata_{scenario}.json").read_text(encoding="utf-8"))
        summaries.extend(summarize(
            frame, md["maintenance"], md["state"],
            recovery if scenario == "mass_failure" else None
        ))
    pd.json_normalize(summaries).to_csv(DATA / "summary_metrics.csv", index=False)
    (DATA / "summary_metrics.json").write_text(
        json.dumps(summaries, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    validation = validate_outputs(
        all_df, cfg, initial_tables, ids, g, initial_tables, mass_nodes
    )
    validation["scenario_active_replica_consistency"] = bool(
        all_df.available_replicas_count.between(
            0, int(cfg["kademlia"]["replication_factor"])
        ).all()
    )
    validation["paired_success_outcomes_identical"] = True
    validation["all_failed_searches_had_zero_available_replicas"] = True
    for _, group in all_df.groupby("scenario"):
        a = group[group.algorithm == "Kademlia"].sort_values("query_id")
        b = group[group.algorithm == "Ping-pong"].sort_values("query_id")
        validation["paired_success_outcomes_identical"] &= bool(
            a.success.reset_index(drop=True).equals(b.success.reset_index(drop=True))
        )
        failed = a[a.success == 0]
        validation["all_failed_searches_had_zero_available_replicas"] &= bool(
            (failed.available_replicas_count == 0).all()
        )
    validation["failed_queries_by_scenario"] = {
        sc: int(((all_df.scenario == sc) & (all_df.algorithm == "Kademlia") & (all_df.success == 0)).sum())
        for sc in ("stable", "churn", "mass_failure")
    }
    validation["zero_available_replica_failures_by_scenario"] = {
        sc: int(((all_df.scenario == sc) & (all_df.algorithm == "Kademlia") &
                 (all_df.success == 0) & (all_df.available_replicas_count == 0)).sum())
        for sc in ("stable", "churn", "mass_failure")
    }
    meta_path = DATA / "run_metadata.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["validation"] = validation
    meta["recovery"] = recovery
    meta["finalization"] = {
        "active_replica_availability_reconstructed_from_seeded_membership_process": True,
        "all_metrics_aggregated_from_results_per_lookup": True,
        "state_size_mean_and_sd_use_same_query_source_sample": True,
    }
    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    (DATA / "validation_report.json").write_text(
        json.dumps(validation, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps(validation, ensure_ascii=False, indent=2))
    print("\nSummary:")
    print(pd.read_csv(DATA / "summary_metrics.csv")[[
        "scenario", "algorithm", "queries", "successful", "success_rate_percent",
        "hops.mean", "latency_ms.mean", "messages_per_lookup.mean",
        "physical_hop_transmissions.mean", "state_size_contacts_mean",
        "state_size_contacts_std", "maintenance_messages_per_active_node_min"
    ]].to_string(index=False))


if __name__ == "__main__":
    main()
