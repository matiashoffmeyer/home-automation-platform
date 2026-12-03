#!/usr/bin/env python3
"""Flet en recorder-DB ind i en anden (skema 53), fx hullet mellem to maskiner.

brug: db_flet.py <ÆLDRE db-kopi (ændres, bliver resultatet)> <NYERE db>
Ingen tidsoverlap (den ældre slutter før den nyere begynder). Kør med HA stoppet.
Brugt 27/11 ved migreringen til OptiPlex; procedure: docs/skifte_drejebog.md.
"""

import sqlite3
import sys
import time

old_p, new_p = sys.argv[1], sys.argv[2]
t0 = time.time()
c = sqlite3.connect(old_p)
c.execute("ATTACH ? AS n", (new_p,))
c.execute("PRAGMA foreign_keys=OFF")


def cols(table, skip=()):
    return [r[1] for r in c.execute(f"PRAGMA main.table_info({table})") if r[1] not in skip]


def check_schema():
    for t in (
        "states",
        "events",
        "statistics",
        "statistics_short_term",
        "statistics_meta",
        "states_meta",
        "state_attributes",
        "event_data",
        "event_types",
        "recorder_runs",
        "statistics_runs",
    ):
        a = [r[1] for r in c.execute(f"PRAGMA main.table_info({t})")]
        b = [r[1] for r in c.execute(f"PRAGMA n.table_info({t})")]
        assert a == b, (t, a, b)
    assert (
        c.execute("select max(last_updated_ts) from main.states").fetchone()[0]
        < c.execute("select min(last_updated_ts) from n.states").fetchone()[0]
    )


check_schema()
cur = c.cursor()
cur.execute("BEGIN")


def off(table, pk):
    return cur.execute(f"select coalesce(max({pk}),0) from main.{table}").fetchone()[0]


# --- metadata maps (by natural key) ---
cur.execute(
    "insert into main.states_meta(entity_id) select entity_id from n.states_meta "
    "where entity_id not in (select entity_id from main.states_meta where entity_id is not null)"
)
cur.execute(
    "create temp table m_meta as select n2.metadata_id nid, m.metadata_id oid "
    "from n.states_meta n2 join main.states_meta m on m.entity_id = n2.entity_id"
)
cur.execute(
    "insert into main.event_types(event_type) select event_type from n.event_types "
    "where event_type not in (select event_type from main.event_types where event_type is not null)"
)
cur.execute(
    "create temp table m_et as select n2.event_type_id nid, m.event_type_id oid "
    "from n.event_types n2 join main.event_types m on m.event_type = n2.event_type"
)

# statistics_meta: remember old last sum/state BEFORE inserting new rows
new_meta_cols = cols("statistics_meta", skip=("id",))
cur.execute(
    f"insert into main.statistics_meta({','.join(new_meta_cols)}) "
    f"select {','.join(new_meta_cols)} from n.statistics_meta "
    "where statistic_id not in (select statistic_id from main.statistics_meta)"
)
cur.execute(
    "create temp table m_sm as select n2.id nid, m.id oid, n2.has_sum has_sum "
    "from n.statistics_meta n2 join main.statistics_meta m on m.statistic_id = n2.statistic_id"
)

# --- id offsets ---
OA, OS, OD, OE = (
    off("state_attributes", "attributes_id"),
    off("states", "state_id"),
    off("event_data", "data_id"),
    off("events", "event_id"),
)

sa = cols("state_attributes")
cur.execute(
    f"insert into main.state_attributes({','.join(sa)}) select "
    + ",".join(f"attributes_id+{OA}" if x == "attributes_id" else x for x in sa)
    + " from n.state_attributes"
)
ed = cols("event_data")
cur.execute(
    f"insert into main.event_data({','.join(ed)}) select "
    + ",".join(f"data_id+{OD}" if x == "data_id" else x for x in ed)
    + " from n.event_data"
)

st = cols("states")
sel = []
for x in st:
    sel.append(
        {
            "state_id": f"s.state_id+{OS}",
            "old_state_id": f"s.old_state_id+{OS}",
            "attributes_id": f"s.attributes_id+{OA}",
            "metadata_id": "(select oid from m_meta where nid=s.metadata_id)",
            "event_id": "NULL",
        }.get(x, "s." + x)
    )
cur.execute(f"insert into main.states({','.join(st)}) select {','.join(sel)} from n.states s")

ev = cols("events")
sel = []
for x in ev:
    sel.append(
        {
            "event_id": f"e.event_id+{OE}",
            "data_id": f"e.data_id+{OD}",
            "event_type_id": "(select oid from m_et where nid=e.event_type_id)",
        }.get(x, "e." + x)
    )
cur.execute(f"insert into main.events({','.join(ev)}) select {','.join(sel)} from n.events e")

# --- statistics with sum continuation ---
offsets = {}
for nid, oid, has_sum in cur.execute("select nid, oid, has_sum from m_sm").fetchall():
    if not has_sum:
        continue
    last = cur.execute(
        "select sum, state from main.statistics where metadata_id=? order by start_ts desc limit 1",
        (oid,),
    ).fetchone()
    first = cur.execute(
        "select sum, state from n.statistics where metadata_id=? order by start_ts limit 1", (nid,)
    ).fetchone()
    if first is None:
        first = cur.execute(
            "select sum, state from n.statistics_short_term where metadata_id=? "
            "order by start_ts limit 1",
            (nid,),
        ).fetchone()
    if not last or last[0] is None or not first or first[0] is None:
        continue
    o = last[0]
    if last[1] is not None and first[1] is not None:
        gap = (first[1] - first[0]) - last[1]
        if gap >= 0:
            o += gap
    offsets[nid] = o
cur.execute("create temp table m_off(nid integer primary key, o real)")
cur.executemany("insert into m_off values (?,?)", offsets.items())

for t in ("statistics", "statistics_short_term"):
    sc = cols(t, skip=("id",))
    sel = []
    for x in sc:
        sel.append(
            {
                "metadata_id": "(select oid from m_sm where nid=s.metadata_id)",
                "sum": "case when s.sum is null then null else s.sum + coalesce((select o from m_off where nid=s.metadata_id),0) end",
            }.get(x, "s." + x)
        )
    cur.execute(f"insert into main.{t}({','.join(sc)}) select {','.join(sel)} from n.{t} s")

# --- runs ---
# close the old DB's open run (the backup was taken mid-run) at its last state
last_old = cur.execute(
    f"select max(last_updated_ts) from main.states where state_id<={OS}"
).fetchone()[0]
rr = cols("recorder_runs", skip=("run_id",))
if "end" in rr:
    import datetime

    cur.execute(
        'update main.recorder_runs set "end"=? where "end" is null',
        (datetime.datetime.fromtimestamp(last_old, datetime.UTC).strftime("%Y-%m-%d %H:%M:%S.%f"),),
    )
qrr = ",".join(f'"{x}"' for x in rr)
cur.execute(
    f"insert into main.recorder_runs({qrr}) select {qrr} from n.recorder_runs order by run_id"
)
sr = cols("statistics_runs", skip=("run_id",))
cur.execute(
    f"insert into main.statistics_runs({','.join(sr)}) select {','.join(sr)} from n.statistics_runs order by run_id"
)

c.commit()
# sanity
bad = c.execute(
    f"select count(*) from main.states where state_id>{OS} and metadata_id is null"
).fetchone()[0]
bad2 = c.execute(
    f"select count(*) from main.events where event_id>{OE} and event_type_id is null"
).fetchone()[0]
print(
    f"offsets A={OA} S={OS} D={OD} E={OE}; sum-continued={len(offsets)}; "
    f"null meta states={bad}, null type events={bad2}; {time.time() - t0:.1f}s"
)
print(c.execute("pragma quick_check").fetchone()[0])
