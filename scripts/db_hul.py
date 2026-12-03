#!/usr/bin/env python3
"""Fill a HOLE in a recorder DB (schema 53) from another machine's DB.

usage: db_hul.py <target db (modified in place; HA stopped)> <source db>

The target has history before and after a hole (a migration that ran on a backup
without the database); the source is the machine that kept recording through it.
Only rows strictly inside the hole are copied: states, events, statistics. A sum
statistic is copied only when the source's sum at the hole's start equals the
target's (same history before the hole) and does not end above the target's first
sum after it; else it is skipped (no jump in the energy graphs).
Used 27/11 after the OptiPlex migration (docs/skifte_drejebog.md, 'Hul i historikken').
"""

import sqlite3
import sys
import time

tgt_p, src_p = sys.argv[1], sys.argv[2]
t0 = time.time()
c = sqlite3.connect(tgt_p)
c.execute("ATTACH ? AS n", (src_p,))
c.execute("PRAGMA foreign_keys=OFF")


def cols(table, skip=()):
    return [r[1] for r in c.execute(f"PRAGMA main.table_info({table})") if r[1] not in skip]


for t in ("states", "events", "statistics", "statistics_meta", "states_meta", "event_types"):
    a = [r[1] for r in c.execute(f"PRAGMA main.table_info({t})")]
    b = [r[1] for r in c.execute(f"PRAGMA n.table_info({t})")]
    assert a == b, (t, a, b)

# the hole = the largest gap between consecutive state timestamps in the target
ts = [r[0] for r in c.execute("select last_updated_ts from main.states order by last_updated_ts")]
gap, i = max((ts[k + 1] - ts[k], k) for k in range(len(ts) - 1))
H0, H1 = ts[i], ts[i + 1]
print(
    f"hul: {time.strftime('%d/%m %H:%M', time.localtime(H0))} -> "
    f"{time.strftime('%d/%m %H:%M', time.localtime(H1))} ({gap / 3600:.1f} t)"
)
assert gap > 3600, "intet hul over 1 time"

cur = c.cursor()
cur.execute("BEGIN")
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


def off(table, pk):
    return cur.execute(f"select coalesce(max({pk}),0) from main.{table}").fetchone()[0]


OA, OS, OD, OE = (
    off("state_attributes", "attributes_id"),
    off("states", "state_id"),
    off("event_data", "data_id"),
    off("events", "event_id"),
)
W = f"last_updated_ts > {H0} and last_updated_ts < {H1}"
WE = f"time_fired_ts > {H0} and time_fired_ts < {H1}"

sa = cols("state_attributes")
cur.execute(
    f"insert into main.state_attributes({','.join(sa)}) select "
    + ",".join(f"attributes_id+{OA}" if x == "attributes_id" else x for x in sa)
    + f" from n.state_attributes where attributes_id in (select attributes_id from n.states where {W})"
)
ed = cols("event_data")
cur.execute(
    f"insert into main.event_data({','.join(ed)}) select "
    + ",".join(f"data_id+{OD}" if x == "data_id" else x for x in ed)
    + f" from n.event_data where data_id in (select data_id from n.events where {WE})"
)

st = cols("states")
sel = [
    {
        "state_id": f"s.state_id+{OS}",
        # a link to a row outside the hole would point at a foreign id
        "old_state_id": f"case when s.old_state_id in (select state_id from n.states where {W}) "
        f"then s.old_state_id+{OS} end",
        "attributes_id": f"s.attributes_id+{OA}",
        "metadata_id": "(select oid from m_meta where nid=s.metadata_id)",
        "event_id": "NULL",
    }.get(x, "s." + x)
    for x in st
]
cur.execute(
    f"insert into main.states({','.join(st)}) select {','.join(sel)} from n.states s where {W}"
)
n_states = cur.rowcount
ev = cols("events")
sel = [
    {
        "event_id": f"e.event_id+{OE}",
        "data_id": f"e.data_id+{OD}",
        "event_type_id": "(select oid from m_et where nid=e.event_type_id)",
    }.get(x, "e." + x)
    for x in ev
]
cur.execute(
    f"insert into main.events({','.join(ev)}) select {','.join(sel)} from n.events e where {WE}"
)
n_events = cur.rowcount

# statistics (hourly). Per measurement: the target's last row before the hole is the
# anchor; the source must hold the same row with the same sum (same history), and its
# rows between the anchor and the target's first row after the hole are copied. A
# sum that ends above the target's continuation lifts every later row (daily counters
# whose reset the 27/11 continuation could not see) -- hourly and short-term alike.
cur.execute(
    "create temp table m_sm as select n2.id nid, m.id oid, m.has_sum has_sum "
    "from n.statistics_meta n2 join main.statistics_meta m on m.statistic_id = n2.statistic_id"
)
sc = cols("statistics", skip=("id",))
n_stat, n_meas, skipped, lifted = 0, 0, 0, 0
for nid, oid, has_sum in cur.execute("select nid, oid, has_sum from m_sm").fetchall():
    anchor = cur.execute(
        "select start_ts, sum from main.statistics where metadata_id=? and start_ts<=? "
        "order by start_ts desc limit 1",
        (oid, H0),
    ).fetchone()
    post = cur.execute(
        "select start_ts, sum from main.statistics where metadata_id=? and start_ts>? "
        "order by start_ts limit 1",
        (oid, H0),
    ).fetchone()
    if anchor is None:
        skipped += 1
        continue
    lo, hi = anchor[0], post[0] if post else H1
    if has_sum:
        same = cur.execute(
            "select sum from n.statistics where metadata_id=? and start_ts=?", (nid, lo)
        ).fetchone()
        if same is None or None in (same[0], anchor[1]) or abs(same[0] - anchor[1]) > 1e-6:
            skipped += 1
            continue
    sel = [str(oid) if x == "metadata_id" else x for x in sc]
    cur.execute(
        f"insert into main.statistics({','.join(sc)}) select {','.join(sel)} from n.statistics "
        "where metadata_id=? and start_ts>? and start_ts<?",
        (nid, lo, hi),
    )
    if cur.rowcount <= 0:
        continue
    n_stat += cur.rowcount
    n_meas += 1
    if has_sum and post and post[1] is not None:
        end = cur.execute(
            "select sum from n.statistics where metadata_id=? and start_ts>? and start_ts<? "
            "order by start_ts desc limit 1",
            (nid, lo, hi),
        ).fetchone()[0]
        if end is not None and end > post[1]:
            for t in ("statistics", "statistics_short_term"):
                cur.execute(
                    f"update main.{t} set sum=sum+? where metadata_id=? and start_ts>=? and sum is not null",
                    (end - post[1], oid, hi),
                )
            lifted += 1
c.commit()

bad = c.execute(
    f"select count(*) from main.states where state_id>{OS} and metadata_id is null"
).fetchone()[0]
print(
    f"states {n_states}, events {n_events}, statistik-rækker {n_stat} "
    f"({n_meas} målinger, {lifted} løftet efter hullet, {skipped} sprunget over); null meta {bad}; {time.time() - t0:.0f}s"
)
print(c.execute("pragma quick_check").fetchone()[0])
