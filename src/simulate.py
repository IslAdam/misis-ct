#!/usr/bin/env python3
"""Reproducible discrete-event comparison: Kademlia FIND_VALUE vs Flood-PING/PONG.

Model commitments:
- Random 160-bit node IDs are assigned independently of physical node indices.
- Kademlia k-buckets have capacity k and are updated by FIND_NODE replies.
- Each FIND_NODE/FIND_VALUE response returns at most k closest contacts.
- Kademlia lookup has alpha asynchronous requests, k-closest termination,
  per-contact timeout and an overall lookup deadline.
- A value is pre-replicated at the r XOR-closest nodes; both algorithms use
  the exact same source, key and replica set for each paired query.
- Churn follows an alternating exponential availability process.
- The mass-failure experiment permanently removes 8% of the nodes at minute 30.
- A refresh cycle runs one FIND_NODE bucket refresh per active node. Joining
  nodes bootstrap through one active peer. Control messages are counted from
  these actual simulated RPCs, not by multiplying a fixed overhead formula.
- Kademlia RPCs are end-to-end over a static transport underlay (intermediate
  routers do not need to run the DHT process); Ping-pong floods application
  peers and therefore uses only active vertices as relays.

This is an explicit abstract network simulator, not a packet-level emulator.
"""
from __future__ import annotations
import argparse, json, math, random, hashlib, time
from collections import defaultdict, deque
from pathlib import Path

import networkx as nx
import numpy as np
import pandas as pd
from scipy.sparse.csgraph import dijkstra

ROOT = Path(__file__).resolve().parents[1]


def load_config(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def make_underlay(n: int, degree: int, rewiring: float, seed: int):
    attempt = 0
    while True:
        g = nx.watts_strogatz_graph(n, degree, rewiring, seed=seed + attempt)
        if nx.is_connected(g):
            break
        attempt += 1
        if attempt > 100:
            raise RuntimeError("Unable to create connected Watts-Strogatz graph")
    adj = [sorted(map(int, g.neighbors(i))) for i in range(n)]
    dist = dijkstra(nx.to_scipy_sparse_array(g, nodelist=range(n), format="csr", dtype=float),
                    directed=False, unweighted=True)
    upper = dist[np.triu_indices(n, 1)]
    stats = {
        "nodes": int(n), "edges": int(g.number_of_edges()),
        "mean_degree": float(np.mean([d for _, d in g.degree()])),
        "mean_shortest_path_hops": float(np.mean(upper)),
        "diameter_hops": int(np.max(dist)),
        "average_clustering": float(nx.average_clustering(g)),
        "connected": bool(nx.is_connected(g)),
        "graph_seed_used": int(seed + attempt),
    }
    return g, adj, dist, stats


def make_ids(n: int, bits: int, seed: int) -> list[int]:
    """Generate unique IDs in random draw order (never sort by physical index)."""
    rng = random.Random(seed)
    vals: set[int] = set()
    out: list[int] = []
    while len(out) < n:
        x = rng.getrandbits(bits)
        if x not in vals:
            vals.add(x)
            out.append(x)
    return out


def xor_bucket(a: int, b: int) -> int:
    return (a ^ b).bit_length() - 1


def build_bucket_catalog(ids: list[int]):
    """For each node, known possible contacts grouped by XOR bucket and XOR-sorted."""
    n = len(ids)
    catalog: list[dict[int, list[int]]] = []
    for i in range(n):
        tmp: dict[int, list[int]] = defaultdict(list)
        idi = ids[i]
        for j in range(n):
            if i == j:
                continue
            tmp[xor_bucket(idi, ids[j])].append(j)
        for b in tmp:
            tmp[b].sort(key=lambda j: idi ^ ids[j])
        catalog.append(dict(tmp))
    return catalog


def initial_routing_tables(catalog, k: int):
    """Warm-start: pre-converged routing state before each scenario's clock starts."""
    return [{b: peers[:k].copy() for b, peers in per_node.items()} for per_node in catalog]


def table_contacts(table: dict[int, list[int]]) -> list[int]:
    out = []
    for bucket in table.values():
        out.extend(bucket)
    return list(dict.fromkeys(out))


def add_contact(tables, node: int, peer: int, ids: list[int], k: int) -> bool:
    if node == peer:
        return False
    b = xor_bucket(ids[node], ids[peer])
    bucket = tables[node].setdefault(b, [])
    if peer in bucket or len(bucket) >= k:
        return False
    bucket.append(peer)
    return True


def remove_contact(tables, node: int, peer: int, ids: list[int]):
    b = xor_bucket(ids[node], ids[peer])
    bucket = tables[node].get(b)
    if bucket and peer in bucket:
        bucket.remove(peer)
        if not bucket:
            tables[node].pop(b, None)


def closest_known_contacts(peer: int, target: int, requester: int,
                           tables, ids: list[int], k: int) -> list[int]:
    """Kademlia reply payload: at most k closest contacts from responder's own table."""
    candidates = [x for x in table_contacts(tables[peer]) if x != requester]
    candidates.sort(key=lambda x: ids[x] ^ target)
    return candidates[:k]


def key_replicas(ids: list[int], key: int, r: int) -> tuple[int, ...]:
    return tuple(sorted(range(len(ids)), key=lambda i: ids[i] ^ key)[:r])


def generate_workload(n: int, count: int, duration: float, ids: list[int], seed: int, r: int):
    rng = np.random.default_rng(seed)
    times = np.sort(rng.uniform(0.0, duration, count))
    keys = [(int(rng.bytes(20).hex(), 16)) for _ in range(count)]
    reps = [key_replicas(ids, key, r) for key in keys]
    return times, keys, reps


def make_churn_events(n: int, duration: float, mean_on: float, mean_off: float, seed: int):
    rng = np.random.default_rng(seed)
    p_off = mean_off / (mean_on + mean_off)
    initial = rng.random(n) >= p_off
    events = []
    for node in range(n):
        state = bool(initial[node])
        t = float(rng.exponential(mean_on if state else mean_off))
        while t < duration:
            state = not state
            events.append((t, node, state))
            t += float(rng.exponential(mean_on if state else mean_off))
    events.sort(key=lambda x: x[0])
    return initial.astype(bool), events


def make_mass_failure(n: int, pct: float, start: float, seed: int):
    rng = np.random.default_rng(seed)
    count = int(round(n * pct / 100.0))
    selected = np.sort(rng.choice(n, count, replace=False))
    return selected.astype(int).tolist()


def kademlia_lookup(source: int, target: int, replicas: set[int] | None,
                    active: np.ndarray, ids: list[int], tables,
                    dist_underlay: np.ndarray, cfg: dict):
    """Asynchronous alpha-parallel FIND_VALUE (replicas!=None) or FIND_NODE (None)."""
    k = int(cfg["bucket_size_k"])
    alpha = int(cfg["parallelism_alpha"])
    max_queries = int(cfg["max_contact_queries"])
    per_contact_timeout = float(cfg["failed_contact_timeout_ms"])
    global_timeout = float(cfg["lookup_timeout_ms"])
    link = float(cfg["_one_way_link_ms"])
    proc = float(cfg["_node_processing_ms"])
    if replicas is not None and source in replicas:
        return {"success": 1, "hops": 0, "latency_ms": 0.0, "messages": 0,
                "physical_hop_transmissions": 0, "rpc_requests": 0, "rpc_responses": 0,
                "timeouts": 0, "contacts_queried": 0, "max_parallel": 0,
                "failed_contacts": [], "learned_contacts": [], "responsive_contacts": []}

    known = set(table_contacts(tables[source]))
    depth = {x: 1 for x in known}
    attempted: set[int] = set()
    inflight_nodes: set[int] = set()
    import heapq
    heap = []
    seq = 0
    now = 0.0
    messages = requests = responses = timeouts = physical = 0
    max_parallel = 0
    failed_contacts: list[int] = []
    learned_contacts: set[int] = set()
    responsive_contacts: set[int] = set()
    success = False
    success_hops = math.nan
    max_reply_contacts = 0

    while now <= global_timeout:
        # Query only the k closest contacts currently known, as in the Kademlia shortlist.
        shortlist = sorted(known, key=lambda x: ids[x] ^ target)[:k]
        while len(heap) < alpha and requests < max_queries:
            candidate = next((x for x in shortlist if x not in attempted and x not in inflight_nodes), None)
            if candidate is None:
                break
            attempted.add(candidate)
            inflight_nodes.add(candidate)
            requests += 1
            messages += 1
            d = int(dist_underlay[source, candidate])
            physical += d  # request travels from initiator to contacted peer
            if active[candidate]:
                completion = now + 2.0 * d * link + proc
                is_live = True
            else:
                completion = now + per_contact_timeout
                is_live = False
            if completion > global_timeout:
                completion = global_timeout
                is_live = False
            heapq.heappush(heap, (completion, seq, candidate, is_live, d))
            seq += 1
            max_parallel = max(max_parallel, len(heap))

        if not heap:
            break
        completion, _, peer, is_live, d = heapq.heappop(heap)
        inflight_nodes.discard(peer)
        now = completion
        if not is_live:
            timeouts += 1
            failed_contacts.append(peer)
            known.discard(peer)  # failed contacts leave the shortlist immediately
            continue

        # A live DHT contact sends exactly one FIND_* response.
        responses += 1
        messages += 1
        physical += d  # response path; request path was charged on launch
        responsive_contacts.add(peer)

        if replicas is not None and peer in replicas:
            success = True
            success_hops = depth.get(peer, 1)
            # Outstanding active RPCs still return their replies; count their traffic,
            # although the value lookup no longer waits for them.
            for _, _, other, other_live, other_d in heap:
                if other_live:
                    responses += 1
                    messages += 1
                    physical += other_d
                    responsive_contacts.add(other)
                else:
                    failed_contacts.append(other)
                    timeouts += 1
            heap.clear()
            break

        referrals = closest_known_contacts(peer, target, source, tables, ids, k)
        max_reply_contacts = max(max_reply_contacts, len(referrals))
        for contact in referrals:
            learned_contacts.add(contact)
            new_depth = depth.get(peer, 1) + 1
            if contact not in known:
                known.add(contact)
                depth[contact] = new_depth
            elif new_depth < depth.get(contact, 10**9):
                depth[contact] = new_depth

    latency = now if success or requests else 0.0
    if not success and (timeouts or heap):
        latency = min(max(now, per_contact_timeout if timeouts else now), global_timeout)
    return {"success": int(success), "hops": float(success_hops) if success else math.nan,
            "latency_ms": float(latency), "messages": int(messages),
            "physical_hop_transmissions": int(physical), "rpc_requests": int(requests),
            "rpc_responses": int(responses), "timeouts": int(timeouts),
            "contacts_queried": int(requests), "max_parallel": int(max_parallel),
            "max_reply_contacts": int(max_reply_contacts),
            "failed_contacts": list(dict.fromkeys(failed_contacts)),
            "learned_contacts": list(learned_contacts),
            "responsive_contacts": list(responsive_contacts)}


def apply_lookup_learning(tables, source: int, result: dict, ids: list[int], k: int):
    # Kademlia only learns nodes from RPC replies; failed peers are evicted after timeout.
    for peer in result.get("failed_contacts", []):
        remove_contact(tables, source, peer, ids)
    for peer in result.get("responsive_contacts", []):
        add_contact(tables, source, peer, ids, k)
    for peer in result.get("learned_contacts", []):
        add_contact(tables, source, peer, ids, k)


def bucket_target(node_id: int, bucket: int, bits: int, rng: random.Random) -> int:
    # XOR distance has highest set bit exactly at `bucket`.
    distance = (1 << bucket) | rng.getrandbits(bucket)
    return node_id ^ distance


def ping_pong_lookup(source: int, replicas: set[int], active: np.ndarray,
                     adj_list: list[list[int]], cfg: dict):
    """Flood PING over active peer links; return PONG along the BFS parent path."""
    if source in replicas:
        return {"success": 1, "hops": 0, "latency_ms": 0.0, "messages": 0,
                "physical_hop_transmissions": 0, "rpc_requests": 0, "rpc_responses": 0,
                "timeouts": 0, "contacts_queried": 0, "max_parallel": 0, "max_reply_contacts": 0}
    visited = bytearray(len(active))
    parent = [-1] * len(active)
    depth = [-1] * len(active)
    q = deque([source])
    visited[source] = 1
    depth[source] = 0
    ping_packets = 0
    target_depth = None
    while q:
        u = q[0]
        if target_depth is not None and depth[u] >= target_depth:
            break
        u = q.popleft()
        for v in adj_list[u]:
            if not active[v] or v == parent[u]:
                continue
            ping_packets += 1  # includes duplicate copies sent over a non-parent edge
            if not visited[v]:
                visited[v] = 1
                parent[v] = u
                depth[v] = depth[u] + 1
                if v in replicas:
                    target_depth = depth[v] if target_depth is None else min(target_depth, depth[v])
                else:
                    q.append(v)
    if target_depth is not None:
        pong_packets = int(target_depth)
        total = ping_packets + pong_packets
        link = float(cfg["_one_way_link_ms"])
        proc = float(cfg["_node_processing_ms"])
        # PING: d links, d-1 forwarding relays and destination processing.
        # PONG: d links and d-1 intermediate forwarding relays; target processing
        # is already included above. Total = 2*d*L + (2*d-1)*P.
        latency = 2.0 * target_depth * link + (2.0 * target_depth - 1.0) * proc
        return {"success": 1, "hops": int(target_depth), "latency_ms": float(latency),
                "messages": int(total), "physical_hop_transmissions": int(total),
                "rpc_requests": int(ping_packets), "rpc_responses": int(pong_packets),
                "timeouts": 0, "contacts_queried": int(sum(visited)), "max_parallel": 0, "max_reply_contacts": 0}
    return {"success": 0, "hops": math.nan, "latency_ms": float(cfg["_lookup_timeout_ms"]),
            "messages": int(ping_packets), "physical_hop_transmissions": int(ping_packets),
            "rpc_requests": int(ping_packets), "rpc_responses": 0, "timeouts": 1,
            "contacts_queried": int(sum(visited)), "max_parallel": 0, "max_reply_contacts": 0}


def availability_over_time(initial: np.ndarray, events, duration: float, permanent_down=None):
    state = initial.copy()
    if permanent_down:
        state[list(permanent_down)] = False
    prev = 0.0
    area = float(state.sum()) * 0.0
    count = int(state.sum())
    for t, node, up in events:
        area += count * (t - prev)
        state[node] = up
        count = int(state.sum())
        prev = t
    area += count * (duration - prev)
    return area / (len(state) * duration)


def table_live_fraction(tables, node: int, active: np.ndarray) -> float:
    contacts = table_contacts(tables[node])
    if not contacts:
        return 1.0
    return float(np.mean(active[np.asarray(contacts, dtype=int)]))


def bootstrap_join(node: int, boot: int, active: np.ndarray, ids: list[int], tables,
                   dist: np.ndarray, k: int, link: float, proc: float):
    """One FIND_NODE(self-ID) bootstrap exchange, returning at most k contacts."""
    if boot == node or not active[boot]:
        return 0, 0, 0
    d = int(dist[node, boot])
    # New/rejoining peer already knows the bootstrap contact; one request and one response.
    add_contact(tables, node, boot, ids, k)
    refs = closest_known_contacts(boot, ids[node], node, tables, ids, k)
    for x in refs:
        add_contact(tables, node, x, ids, k)
    add_contact(tables, boot, node, ids, k)
    return 2, 2 * d, 1


def run_scenario(name: str, cfg: dict, ids: list[int], tables_initial,
                 adj_list, dist, times, keys, replicas, init_active, events,
                 permanent_down=None):
    n = cfg["nodes"]
    kd_cfg = dict(cfg["kademlia"])
    kd_cfg.update({"_one_way_link_ms": cfg["network_timing"]["one_way_link_ms"],
                   "_node_processing_ms": cfg["network_timing"]["node_processing_ms"]})
    pp_cfg = {"_lookup_timeout_ms": cfg["ping_pong"]["lookup_timeout_ms"],
              "_one_way_link_ms": cfg["network_timing"]["one_way_link_ms"],
              "_node_processing_ms": cfg["network_timing"]["node_processing_ms"]}
    tables = [{b: list(v) for b, v in tb.items()} for tb in tables_initial]
    active = init_active.copy()
    event_i = 0
    refresh = float(kd_cfg["routing_table_refresh_minutes"])
    next_refresh = float(kd_cfg["refresh_phase_minutes"])
    k = int(kd_cfg["bucket_size_k"])
    bits = int(kd_cfg["id_bits"])
    rng = np.random.default_rng(cfg["seed"] + (1 if name == "stable" else 2 if name == "churn" else 3))
    rng_py = random.Random(cfg["seed"] + (11 if name == "stable" else 12 if name == "churn" else 13))
    maintenance_msgs = 0
    maintenance_physical = 0
    maintenance_queries = 0
    bootstrap_queries = 0
    refresh_cursor = np.zeros(n, dtype=np.int32)
    records = []
    table_size_samples = []
    active_node_minutes = 0.0
    previous_time = 0.0
    active_count = int(active.sum())
    event_log = []
    lookup_deadline = float(kd_cfg["lookup_timeout_ms"])
    pp_cfg["_lookup_timeout_ms"] = lookup_deadline

    def do_refresh(current_active, at_time):
        nonlocal maintenance_msgs, maintenance_physical, maintenance_queries
        # One real FIND_NODE refresh per active node and cycle. The node targets a
        # random ID in one k-bucket; bucket choice rotates to cover all populated buckets.
        nodes = np.flatnonzero(current_active)
        rng.shuffle(nodes)
        for node in nodes:
            buckets = sorted(tables[int(node)].keys())
            if not buckets:
                continue
            ix = int(refresh_cursor[node] % len(buckets))
            b = buckets[ix]
            refresh_cursor[node] += 1
            target = bucket_target(ids[int(node)], int(b), bits, rng_py)
            res = kademlia_lookup(int(node), target, None, current_active, ids,
                                  tables, dist, kd_cfg)
            apply_lookup_learning(tables, int(node), res, ids, k)
            maintenance_msgs += int(res["messages"])
            maintenance_physical += int(res["physical_hop_transmissions"])
            maintenance_queries += 1
        event_log.append({"time_min": float(at_time), "type": "refresh",
                          "active_nodes": int(current_active.sum()),
                          "messages": int(maintenance_msgs)})

    # Permanent mass departures are applied only at the event time (minute 30),
    # never at scenario initialization.
    # Events contain churn flips; for mass failure the selected set leaves at t=30.
    mass_done = False
    mass_time = float(cfg["mass_failure"]["time_minute"])
    permanent_set = set(permanent_down or [])

    for qi, query_time in enumerate(times):
        t = float(query_time)
        while True:
            et = events[event_i][0] if event_i < len(events) else math.inf
            mt = mass_time if name == "mass_failure" and not mass_done else math.inf
            rt = next_refresh if next_refresh < cfg["duration_minutes"] else math.inf
            action_t = min(et, mt, rt)
            if action_t > t:
                break
            # Accumulate active node time for maintenance normalization.
            active_node_minutes += active_count * (action_t - previous_time)
            previous_time = action_t
            if mt == action_t:
                for node in permanent_set:
                    if active[node]:
                        active[node] = False
                active_count = int(active.sum())
                mass_done = True
                event_log.append({"time_min": float(action_t), "type": "mass_leave",
                                  "nodes": len(permanent_set), "active_nodes": active_count})
            elif et == action_t:
                _, node, up = events[event_i]
                event_i += 1
                if name == "mass_failure" and node in permanent_set:
                    continue
                if up and not active[node]:
                    active[node] = True
                    # A rejoining node uses a bootstrap contact, it does not copy another
                    # node's complete routing table.
                    boot_candidates = np.flatnonzero(active)
                    boot_candidates = boot_candidates[boot_candidates != node]
                    if len(boot_candidates):
                        boot = int(boot_candidates[int(rng.integers(0, len(boot_candidates)))])
                        msgs, phys, qcount = bootstrap_join(node, boot, active, ids, tables, dist,
                                                            k, pp_cfg["_one_way_link_ms"],
                                                            pp_cfg["_node_processing_ms"])
                        maintenance_msgs += msgs
                        maintenance_physical += phys
                        bootstrap_queries += qcount
                else:
                    active[node] = False
                active_count = int(active.sum())
            else:
                do_refresh(active, action_t)
                next_refresh += refresh
        active_node_minutes += active_count * (t - previous_time)
        previous_time = t

        active_nodes = np.flatnonzero(active)
        if len(active_nodes) == 0:
            raise RuntimeError("No active source nodes")
        source = int(active_nodes[int(rng.integers(0, len(active_nodes)))])
        reps = tuple(replicas[qi])
        rep_set = set(reps)
        kad = kademlia_lookup(source, keys[qi], rep_set, active, ids, tables, dist, kd_cfg)
        apply_lookup_learning(tables, source, kad, ids, k)
        ping = ping_pong_lookup(source, rep_set, active, adj_list, pp_cfg)
        source_state_size = len(table_contacts(tables[source]))
        source_live_fraction = table_live_fraction(tables, source, active)
        for alg, result in (("Kademlia", kad), ("Ping-pong", ping)):
            records.append({
                "scenario": name, "algorithm": alg, "query_id": qi,
                "time_min": t, "minute": min(int(t), int(cfg["duration_minutes"] - 1)),
                "source": source, "key_hex": f"{keys[qi]:040x}",
                "replicas": ";".join(map(str, reps)),
                "success": int(result["success"]), "hops": result["hops"],
                "latency_ms": result["latency_ms"], "messages": result["messages"],
                "physical_hop_transmissions": result["physical_hop_transmissions"],
                "rpc_requests": result["rpc_requests"], "rpc_responses": result["rpc_responses"],
                "timeouts": result["timeouts"], "contacts_queried": result["contacts_queried"],
                "max_parallel": result["max_parallel"],
                "max_reply_contacts": result.get("max_reply_contacts", 0),
                "source_active": 1,
                "active_node_count": int(active_count),
                "available_replicas_count": int(active[np.asarray(reps, dtype=int)].sum()),
                "state_size_contacts": float(source_state_size) if alg == "Kademlia" else 0.0,
                "routing_table_live_fraction": source_live_fraction if alg == "Kademlia" else np.nan,
            })
        table_size_samples.append(source_state_size)
        if (qi + 1) % 3000 == 0:
            print(f"{name}: {qi+1}/{len(times)}", flush=True)

    # Continue processing churn and maintenance events after the last sampled
    # query so the active-node-minute denominator and final state cover all 60 min.
    while True:
        et = events[event_i][0] if event_i < len(events) else math.inf
        mt = mass_time if name == "mass_failure" and not mass_done else math.inf
        rt = next_refresh if next_refresh < cfg["duration_minutes"] else math.inf
        action_t = min(et, mt, rt)
        if action_t >= cfg["duration_minutes"]:
            break
        active_node_minutes += active_count * (action_t - previous_time)
        previous_time = action_t
        if mt == action_t:
            for node in permanent_set:
                if active[node]:
                    active[node] = False
            active_count = int(active.sum())
            mass_done = True
            event_log.append({"time_min": float(action_t), "type": "mass_leave",
                              "nodes": len(permanent_set), "active_nodes": active_count})
        elif et == action_t:
            _, node, up = events[event_i]
            event_i += 1
            if name == "mass_failure" and node in permanent_set:
                continue
            if up and not active[node]:
                active[node] = True
                boot_candidates = np.flatnonzero(active)
                boot_candidates = boot_candidates[boot_candidates != node]
                if len(boot_candidates):
                    boot = int(boot_candidates[int(rng.integers(0, len(boot_candidates)))])
                    msgs, phys, qcount = bootstrap_join(node, boot, active, ids, tables, dist,
                                                        k, pp_cfg["_one_way_link_ms"],
                                                        pp_cfg["_node_processing_ms"])
                    maintenance_msgs += msgs
                    maintenance_physical += phys
                    bootstrap_queries += qcount
            else:
                active[node] = False
            active_count = int(active.sum())
        else:
            do_refresh(active, action_t)
            next_refresh += refresh
    active_node_minutes += active_count * (cfg["duration_minutes"] - previous_time)
    df = pd.DataFrame(records)
    df.attrs["event_log"] = event_log
    initial_active_table_sizes = [len(table_contacts(tables_initial[i])) for i in np.flatnonzero(init_active)]
    state_stats = {
        "initial_mean_contacts": float(np.mean(initial_active_table_sizes)) if initial_active_table_sizes else 0.0,
        "initial_std_contacts": float(np.std(initial_active_table_sizes, ddof=1)) if len(initial_active_table_sizes) > 1 else 0.0,
        "mean_query_source_contacts": float(np.mean(table_size_samples)) if table_size_samples else 0.0,
        "std_query_source_contacts": float(np.std(table_size_samples, ddof=1)) if len(table_size_samples) > 1 else 0.0,
    }
    overhead = maintenance_msgs / active_node_minutes if active_node_minutes > 0 else 0.0
    availability = availability_over_time(init_active, events, cfg["duration_minutes"], permanent_set)
    if name == "mass_failure":
        # Recompute availability with the permanent mass departure included.
        availability = 1.0 - len(permanent_set) / n * (cfg["duration_minutes"] - mass_time) / cfg["duration_minutes"]
    maintenance = {
        "Kademlia": float(overhead), "Ping-pong": 0.0,
        "total_control_messages": int(maintenance_msgs),
        "control_physical_hop_transmissions": int(maintenance_physical),
        "refresh_queries": int(maintenance_queries), "bootstrap_queries": int(bootstrap_queries),
        "active_node_minutes": float(active_node_minutes),
    }
    events_meta = {
        "joins": int(sum(1 for x in events if x[2])),
        "leaves": int(sum(1 for x in events if not x[2])) + (len(permanent_set) if name == "mass_failure" else 0),
        "realized_availability_percent": float(availability * 100),
        "refresh_queries": int(maintenance_queries),
        "bootstrap_queries": int(bootstrap_queries),
        "permanent_departures": int(len(permanent_set) if name == "mass_failure" else 0),
    }
    return df, maintenance, state_stats, events_meta, event_log


def summarize(df: pd.DataFrame, maintenance: dict, state_stats: dict, recovery: dict | None):
    rows = []
    for alg in ("Kademlia", "Ping-pong"):
        a = df[df.algorithm == alg]
        ok = a[a.success == 1]
        def stats(col):
            z = pd.to_numeric(ok[col], errors="coerce").dropna().astype(float)
            if not len(z):
                return {"mean": None, "std": None, "median": None, "p95": None}
            return {"mean": float(z.mean()), "std": float(z.std(ddof=1)) if len(z) > 1 else 0.0,
                    "median": float(z.median()), "p95": float(z.quantile(.95))}
        r = {"scenario": str(a.scenario.iloc[0]), "algorithm": alg,
             "queries": int(len(a)), "successful": int(a.success.sum()),
             "failed": int(len(a) - a.success.sum()), "success_rate_percent": float(a.success.mean() * 100),
             "hops": stats("hops"), "latency_ms": stats("latency_ms"),
             "messages_per_lookup": stats("messages"),
             "physical_hop_transmissions": stats("physical_hop_transmissions"),
             "contacts_queried": stats("contacts_queried"),
             "state_size_contacts_mean": state_stats["mean_query_source_contacts"] if alg == "Kademlia" else 0.0,
             "state_size_contacts_std": state_stats["std_query_source_contacts"] if alg == "Kademlia" else 0.0,
             "maintenance_messages_per_active_node_min": maintenance[alg],
             "maintenance_total_messages": maintenance["total_control_messages"] if alg == "Kademlia" else 0,
             "service_recovery_minutes": recovery.get("service_recovery_minutes", {}).get(alg) if recovery else None,
             "routing_state_recovery_minutes": recovery.get("routing_state_recovery_minutes", {}).get(alg) if recovery else None,
             "recovery_status": recovery.get("status", "") if recovery else "not_applicable"}
        rows.append(r)
    return rows


def make_timeseries(all_df: pd.DataFrame):
    rows=[]
    for (sc, alg, minute), g in all_df.groupby(["scenario", "algorithm", "minute"], sort=True):
        ok = g[g.success == 1]
        rows.append({"scenario": sc, "algorithm": alg, "minute": int(minute), "queries": int(len(g)),
                     "success_rate_percent": float(g.success.mean() * 100),
                     "hops_mean": float(ok.hops.mean()) if len(ok) else np.nan,
                     "latency_mean_ms": float(ok.latency_ms.mean()) if len(ok) else np.nan,
                     "messages_mean": float(ok.messages.mean()) if len(ok) else np.nan,
                     "physical_hop_transmissions_mean": float(ok.physical_hop_transmissions.mean()) if len(ok) else np.nan,
                     "state_size_contacts_mean": float(g[g.algorithm == "Kademlia"].state_size_contacts.mean()) if alg == "Kademlia" else 0.0,
                     "routing_table_live_fraction_mean": float(g[g.algorithm == "Kademlia"].routing_table_live_fraction.mean()) if alg == "Kademlia" else np.nan})
    return pd.DataFrame(rows)


def compute_recovery(ts: pd.DataFrame, baseline_start: int, failure_minute: int, n_nodes: int, duration: int):
    out = {"service_recovery_minutes": {}, "routing_state_recovery_minutes": {}, "baseline": {}, "status": {}}
    for alg in ("Kademlia", "Ping-pong"):
        z = ts[(ts.scenario == "mass_failure") & (ts.algorithm == alg)].sort_values("minute")
        base = z[(z.minute >= baseline_start) & (z.minute < failure_minute)].success_rate_percent.mean()
        if pd.isna(base):
            base = 100.0
        threshold = 0.95 * base
        out["baseline"][alg] = float(base)
        degraded = z[(z.minute >= failure_minute) & (z.success_rate_percent < threshold)]
        if degraded.empty:
            out["service_recovery_minutes"][alg] = None
            service_status = "Порог 95% базовой успешности не пересекался; восстановление сервиса не требовалось."
        else:
            last_bad = int(degraded.minute.max())
            recovered = z[(z.minute > last_bad) & (z.success_rate_percent >= threshold)]
            if recovered.empty:
                out["service_recovery_minutes"][alg] = None
                service_status = "Порог успешности не восстановлен до конца наблюдения."
            else:
                rt = int(recovered.minute.min())
                out["service_recovery_minutes"][alg] = float(max(0, rt - failure_minute))
                service_status = f"Порог восстановлен к минуте {rt}."
        if alg == "Kademlia":
            pre = z[(z.minute >= baseline_start) & (z.minute < failure_minute)].routing_table_live_fraction_mean.mean()
            if pd.isna(pre): pre = 1.0
            target = 0.95 * float(pre)
            after = z[z.minute >= failure_minute]
            below = after[after.routing_table_live_fraction_mean < target]
            if below.empty:
                out["routing_state_recovery_minutes"][alg] = None
                route_status = "Доля активных контактов в таблицах не опускалась ниже порога."
            else:
                last_bad = int(below.minute.max())
                good = after[(after.minute > last_bad) & (after.routing_table_live_fraction_mean >= target)]
                if good.empty:
                    out["routing_state_recovery_minutes"][alg] = None
                    route_status = "Порог живых контактов в таблицах не достигнут до конца наблюдения."
                else:
                    rt = int(good.minute.min())
                    out["routing_state_recovery_minutes"][alg] = float(rt - failure_minute)
                    route_status = f"Доля активных контактов восстановилась к минуте {rt}."
        else:
            out["routing_state_recovery_minutes"][alg] = None
            route_status = "Ping-pong не хранит таблиц маршрутизации."
        out["status"][alg] = service_status + " " + route_status
    return out


def audit_id_independence(g, ids):
    edge_gap=[]; xor_bucket=[]
    for u,v in g.edges():
        edge_gap.append(abs(int(u)-int(v)))
        xor_bucket.append(xor_bucket_fn(ids[int(u)], ids[int(v)]))
    return {"pearson_physical_index_gap_vs_xor_bucket": float(np.corrcoef(edge_gap, xor_bucket)[0,1]),
            "spearman_physical_index_gap_vs_xor_bucket": float(pd.Series(edge_gap).corr(pd.Series(xor_bucket), method="spearman")),
            "id_assignment": "independent random 160-bit IDs in draw order; not sorted by physical node index"}


def xor_bucket_fn(a,b):
    return (a^b).bit_length()-1


def validate_outputs(all_df, cfg, tables, ids, g, initial_tables, mass_nodes):
    expected = cfg["requests_per_scenario"] * 3 * 2
    checks = {}
    checks["expected_row_count"] = int(len(all_df)) == int(expected)
    checks["rows_total"] = int(len(all_df))
    checks["per_scenario_algorithm_counts"] = {f"{sc}/{alg}": int(v) for (sc,alg),v in all_df.groupby(["scenario","algorithm"]).size().items()}
    checks["all_source_replicas_paired"] = True
    for sc, s in all_df.groupby("scenario"):
        a=s[s.algorithm=="Kademlia"].sort_values("query_id")
        b=s[s.algorithm=="Ping-pong"].sort_values("query_id")
        checks["all_source_replicas_paired"] &= bool(
            a.source.reset_index(drop=True).equals(b.source.reset_index(drop=True)) and
            a.replicas.reset_index(drop=True).equals(b.replicas.reset_index(drop=True)) and
            a.time_min.reset_index(drop=True).equals(b.time_min.reset_index(drop=True)) and
            a.key_hex.reset_index(drop=True).equals(b.key_hex.reset_index(drop=True)))
    paired_success = True
    failed_without_replica = True
    for sc, s in all_df.groupby("scenario"):
        a=s[s.algorithm=="Kademlia"].sort_values("query_id")
        b=s[s.algorithm=="Ping-pong"].sort_values("query_id")
        paired_success &= bool(a.success.reset_index(drop=True).equals(b.success.reset_index(drop=True)))
        failed = a[a.success==0]
        failed_without_replica &= bool((failed.available_replicas_count==0).all())
    checks["paired_success_outcomes_identical"] = bool(paired_success)
    checks["all_failed_searches_had_zero_available_replicas"] = bool(failed_without_replica)
    checks["replica_availability_recorded"] = bool("available_replicas_count" in all_df.columns and all_df.available_replicas_count.between(0, int(cfg["kademlia"]["replication_factor"])).all())
    checks["all_sources_active_by_generation"] = bool(all_df.source_active.eq(1).all())
    checks["unique_algorithm_query_keys"] = bool(~all_df.duplicated(["scenario","algorithm","query_id"]).any())
    checks["success_values_binary"] = bool(all_df.success.isin([0,1]).all())
    checks["nonnegative_messages_and_transmissions"] = bool((all_df.messages.ge(0).all() and all_df.physical_hop_transmissions.ge(0).all()))
    checks["k_bucket_capacity_respected_initial"] = bool(all(len(v)<=cfg["kademlia"]["bucket_size_k"] for tb in initial_tables for v in tb.values()))
    checks["no_self_contacts_initial"] = bool(all(i not in table_contacts(tb) for i,tb in enumerate(initial_tables)))
    checks["graph_connected"] = bool(nx.is_connected(g))
    checks["mass_failure_selected_count"] = int(round(cfg["nodes"]*cfg["mass_failure"]["nodes_percent"]/100))
    checks["id_independence"] = audit_id_independence(g,ids)
    checks["max_parallel_observed"] = int(all_df[all_df.algorithm=="Kademlia"].max_parallel.max())
    checks["alpha_limit_respected"] = checks["max_parallel_observed"] <= cfg["kademlia"]["parallelism_alpha"]
    kadrows = all_df[all_df.algorithm=="Kademlia"]
    checks["max_find_reply_contacts"] = int(kadrows.max_reply_contacts.max())
    checks["find_reply_respects_k"] = checks["max_find_reply_contacts"] <= cfg["kademlia"]["bucket_size_k"]
    checks["kad_messages_equal_rpc_requests_plus_responses"] = bool((kadrows.messages == kadrows.rpc_requests + kadrows.rpc_responses).all())
    pp_rows = all_df[all_df.algorithm=="Ping-pong"]
    checks["ping_physical_transmissions_equal_messages"] = bool((pp_rows.physical_hop_transmissions == pp_rows.messages).all())
    checks["kad_physical_transmissions_cover_messages"] = bool((kadrows.physical_hop_transmissions >= kadrows.messages).all())
    mass_rows = all_df[all_df.scenario=="mass_failure"]
    down = set(mass_nodes)
    pre = mass_rows[mass_rows.time_min < cfg["mass_failure"]["time_minute"]]
    post = mass_rows[mass_rows.time_min >= cfg["mass_failure"]["time_minute"]]
    checks["mass_failure_nodes_active_before_30"] = bool((pre.active_node_count == cfg["nodes"]).all())
    checks["mass_failure_nodes_never_sources_after_30"] = bool((post.active_node_count == cfg["nodes"] - len(down)).all() and not (set(post.source.unique()) & down))
    checks["mass_failure_pre_event_query_count"] = int(pre.query_id.nunique())
    checks["mass_failure_post_event_query_count"] = int(post.query_id.nunique())
    checks["latencies_finite_successful"] = bool(np.isfinite(all_df[all_df.success==1].latency_ms).all())
    checks["no_missing_hops_successful"] = bool(all_df[all_df.success==1].hops.notna().all())
    return checks


def sha256(path: Path):
    h=hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda:f.read(1<<20),b''):
            h.update(chunk)
    return h.hexdigest()


def main():
    ap=argparse.ArgumentParser()
    ap.add_argument('--config',type=Path,default=ROOT/'config'/'experiment.json')
    ap.add_argument('--out',type=Path,default=ROOT/'data')
    ap.add_argument('--scenario',choices=['stable','churn','mass_failure','all'],default='all')
    args=ap.parse_args()
    cfg=load_config(args.config); args.out.mkdir(parents=True,exist_ok=True)
    seed=int(cfg['seed']); n=int(cfg['nodes']); bits=int(cfg['kademlia']['id_bits'])
    g,adj,dist,gstats=make_underlay(n,cfg['graph']['degree'],cfg['graph']['rewiring_probability'],seed)
    ids=make_ids(n,bits,seed+1000)
    catalog=build_bucket_catalog(ids)
    initial_tables=initial_routing_tables(catalog,int(cfg['kademlia']['bucket_size_k']))
    times,keys,reps=generate_workload(n,cfg['requests_per_scenario'],cfg['duration_minutes'],ids,seed+2000,int(cfg['kademlia']['replication_factor']))
    initial_churn,churn_events=make_churn_events(n,cfg['duration_minutes'],cfg['churn']['mean_online_minutes'],cfg['churn']['mean_offline_minutes'],seed+3000)
    mass_nodes=make_mass_failure(n,cfg['mass_failure']['nodes_percent'],cfg['mass_failure']['time_minute'],seed+4000)
    scenarios = {
      'stable': (np.ones(n,dtype=bool), [], []),
      'churn': (initial_churn, churn_events, []),
      'mass_failure': (np.ones(n,dtype=bool), [], mass_nodes),
    }
    selected=list(scenarios) if args.scenario=='all' else [args.scenario]
    meta={"config":cfg,"graph":gstats,"id_independence":audit_id_independence(g,ids),
          "replication_factor":int(cfg['kademlia']['replication_factor']),
          "id_assignment":"160-bit uniformly drawn unique values, retained in random draw order",
          "workload":{"queries_per_scenario_algorithm":int(cfg['requests_per_scenario']),
                      "total_paired_keys":int(len(keys)),"source_selection":"uniform among active nodes at each query time",
                      "query_time_distribution":"uniform over [0, 60 min], sorted chronologically"},
          "mass_failure_selected_nodes":mass_nodes}
    for sc in selected:
        print(f"Running {sc} ...",flush=True)
        init,events,permanent=scenarios[sc]
        df,maintenance,state,event_meta,event_log=run_scenario(sc,cfg,ids,initial_tables,adj,dist,
                                                                times,keys,reps,init,events,permanent)
        df.to_csv(args.out/f'results_{sc}.csv',index=False)
        (args.out/f'metadata_{sc}.json').write_text(json.dumps({"maintenance":maintenance,"state":state,
          "events":event_meta,"event_log":event_log},ensure_ascii=False,indent=2),encoding='utf-8')
    req=[args.out/f'results_{s}.csv' for s in ('stable','churn','mass_failure')]
    if not all(x.exists() for x in req):
        print('Scenario saved. Run the remaining scenarios to create aggregate data.')
        return
    frames=[pd.read_csv(x) for x in req]
    all_df=pd.concat(frames,ignore_index=True)
    all_df.to_csv(args.out/'results_per_lookup.csv',index=False)
    ts=make_timeseries(all_df); ts.to_csv(args.out/'timeseries_by_minute.csv',index=False)
    mf=cfg['mass_failure']
    recovery=compute_recovery(ts,20,int(mf['time_minute']),n,int(cfg['duration_minutes']))
    summaries=[]
    for sc,frame in zip(('stable','churn','mass_failure'),frames):
        md=json.loads((args.out/f'metadata_{sc}.json').read_text(encoding='utf-8'))
        summaries.extend(summarize(frame,md['maintenance'],md['state'],recovery if sc=='mass_failure' else None))
    pd.json_normalize(summaries).to_csv(args.out/'summary_metrics.csv',index=False)
    (args.out/'summary_metrics.json').write_text(json.dumps(summaries,ensure_ascii=False,indent=2),encoding='utf-8')
    meta['recovery']=recovery
    meta['validation']=validate_outputs(all_df,cfg,initial_tables,ids,g,initial_tables,mass_nodes)
    meta['scenarios']={sc:json.loads((args.out/f'metadata_{sc}.json').read_text(encoding='utf-8')) for sc in ('stable','churn','mass_failure')}
    (args.out/'run_metadata.json').write_text(json.dumps(meta,ensure_ascii=False,indent=2),encoding='utf-8')
    (args.out/'validation_report.json').write_text(json.dumps(meta['validation'],ensure_ascii=False,indent=2,default=str),encoding='utf-8')
    print(pd.json_normalize(summaries)[['scenario','algorithm','queries','successful','success_rate_percent',
          'hops.mean','latency_ms.mean','messages_per_lookup.mean','physical_hop_transmissions.mean',
          'state_size_contacts_mean','maintenance_messages_per_active_node_min']].to_string(index=False))
    print('Rows:',len(all_df),'validation:',meta['validation'])

if __name__=='__main__': main()
