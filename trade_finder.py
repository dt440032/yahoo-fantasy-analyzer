#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
trade_finder.py
Generate 1-for-1 trade suggestions using projections.csv

Inputs:
  - projections.csv with columns:
      player_id,name,pos_primary,team_key,ros_points
  (produced by your import scripts)

Outputs:
  - trade_ideas.csv (ranked suggestions)
  - console print of top suggestions

CLI:
  python trade_finder.py --threshold-sum 0.8 --min-each 0.1 --top-bench 8 --max-per-team 12
"""

from __future__ import annotations
import argparse
import itertools
import math
from typing import Dict, List, Tuple

import pandas as pd
from yahoo_oauth import OAuth2
import yahoo_fantasy_api as yfa

# Base positions; we can optionally include K/DEF via CLI flag
POS_BASE = {"QB", "RB", "WR", "TE"}

# -------------------------------
# Yahoo helpers
# -------------------------------

def get_league(oauth) -> yfa.League:
    gm = yfa.Game(oauth, "nfl")
    lids = gm.league_ids()
    if not lids:
        raise RuntimeError("No NFL leagues found on this Yahoo account.")
    return yfa.League(oauth, lids[0])

def build_team_name_map_and_keys(lg, proj: pd.DataFrame) -> Tuple[Dict[str, str], List[str]]:
    """
    Return (team_name_map, team_keys) robustly across different shapes
    of lg.teams() responses. Fall back to standings/team_details, then projections.
    """
    team_name_map: Dict[str, str] = {}
    team_keys: List[str] = []

    try:
        teams_obj = lg.teams()
    except Exception:
        teams_obj = None

    if isinstance(teams_obj, dict):
        # {team_key: could be plain name OR a full team dict}
        tmp = {}
        for k, v in teams_obj.items():
            if isinstance(v, dict):
                tmp[str(k)] = v.get("name", str(k))
            else:
                tmp[str(k)] = str(v)
        team_name_map = tmp
        team_keys = list(team_name_map.keys())

    elif isinstance(teams_obj, list):
        # Could be list of dicts OR list of strings
        if teams_obj and isinstance(teams_obj[0], dict):
            for t in teams_obj:
                tk = t.get("team_key")
                nm = t.get("name", tk)
                if tk:
                    team_name_map[tk] = nm
            team_keys = list(team_name_map.keys())
        else:
            # assume list of team_key strings
            team_keys = [str(x) for x in teams_obj]
            team_name_map = {k: k for k in team_keys}

    elif teams_obj:
        # Some other iterable of team_key strings
        try:
            team_keys = list(teams_obj)
            team_name_map = {str(k): str(k) for k in team_keys}
        except Exception:
            pass

    # Fallback: league endpoints
    if not team_name_map:
        for getter_name in ("team_details", "standings"):
            getter = getattr(lg, getter_name, None)
            if getter:
                try:
                    details = getter()  # list of dicts
                    for d in details:
                        if isinstance(d, dict) and "team_key" in d and "name" in d:
                            team_name_map[d["team_key"]] = d["name"]
                    if team_name_map:
                        team_keys = list(team_name_map.keys())
                        break
                except Exception:
                    pass

    # Final fallback: derive keys from projections
    if not team_keys:
        try:
            team_keys = sorted(proj["team_key"].dropna().unique().tolist())
            for k in team_keys:
                team_name_map.setdefault(k, k)
        except Exception:
            pass
    # Ensure values are plain strings (some paths above might still pass a dict)
    for k, v in list(team_name_map.items()):
        if isinstance(v, dict):
            team_name_map[k] = v.get("name", str(v))
        else:
            team_name_map[k] = str(v)

    print(f"[info] Loaded {len(team_keys)} teams.")
    return team_name_map, team_keys


# -------------------------------
# Starters / FLEX from league settings (robust)
# -------------------------------

def get_starters_and_flex(lg) -> Tuple[Dict[str, int], int]:
    """
    Parse roster positions from Yahoo settings robustly.
    Handles:
      - list of dicts: [{'position':'QB','count':1}, ...]
      - dict mapping: {'QB': 1, 'RB': 2, 'WR': 2, 'TE': 1, 'W/R/T': 1, ...}
      - list of strings: ['QB','RB','RB','WR','WR','TE','W/R/T',...]
    Falls back to {QB:1,RB:2,WR:2,TE:1}, FLEX=1 if parsing yields zeros.
    """
    # defaults
    starters = {"QB": 1, "RB": 2, "WR": 2, "TE": 1}
    flex = 1

    try:
        st = lg.settings() or {}
        rps = st.get("roster_positions")
        if not rps:
            # Sometimes settings nests deeper
            rps = st.get("roster", {}).get("positions") or st.get("positions")

        # reset; we’ll rebuild from what we find
        pos_counts = {"QB": 0, "RB": 0, "WR": 0, "TE": 0}
        flex_count = 0

        def add_pos(p: str, c: int = 1):
            nonlocal flex_count
            p = str(p or "").upper().strip()
            if p in pos_counts:
                pos_counts[p] += int(c)
            elif p in ("W/R/T", "WR/RB/TE", "RB/WR/TE"):
                flex_count += int(c)
            # ignore BN, IR, K, DEF/DST for trade purposes

        if isinstance(rps, list):
            # Could be list[dict] or list[str]
            if rps and isinstance(rps[0], dict):
                for item in rps:
                    add_pos(item.get("position") or item.get("pos") or item.get("slot"),
                            item.get("count", 1))
            else:
                # list of strings; count occurrences
                for p in rps:
                    add_pos(p, 1)

        elif isinstance(rps, dict):
            # direct mapping: { 'QB':1, 'RB':2, ... }
            for k, v in rps.items():
                add_pos(k, v if isinstance(v, int) else 1)

        # apply sanity bounds
        for k in pos_counts:
            pos_counts[k] = max(0, min(5, int(pos_counts[k])))
        flex_count = max(0, min(3, int(flex_count)))

        # if everything parsed to zero, use defaults
        if sum(pos_counts.values()) == 0 and flex_count == 0:
            starters = {"QB": 1, "RB": 2, "WR": 2, "TE": 1}
            flex = 1
        else:
            starters = pos_counts
            flex = flex_count

    except Exception:
        starters = {"QB": 1, "RB": 2, "WR": 2, "TE": 1}
        flex = 1

    print(f"[info] Starters: {starters} | FLEX: {flex}")
    return starters, flex

# -------------------------------
# Projection / VORP helpers
# -------------------------------

def compute_replacement_levels(df: pd.DataFrame, starters: Dict[str, int], flex: int, n_teams: int, pos_set: set) -> Dict[str, float]:
    """
    Replacement level ~ the ros_points at the projected starter boundary across the league.
    FLEX slots split proportionally across RB/WR/TE by rostered supply.
    """
    repl: Dict[str, float] = {}
    for pos in pos_set:
        total_starters = starters.get(pos, 0) * n_teams

        if pos in ("RB", "WR", "TE") and flex > 0:
            supply_counts = {
                "RB": len(df[df.pos_primary == "RB"]),
                "WR": len(df[df.pos_primary == "WR"]),
                "TE": len(df[df.pos_primary == "TE"]),
            }
            supply_sum = sum(supply_counts.values()) or 1
            share = supply_counts[pos] / supply_sum
            total_starters += int(round(share * (flex * n_teams)))

        pool = df[df.pos_primary == pos].sort_values("ros_points", ascending=False).reset_index(drop=True)
        if total_starters <= 0 or pool.empty:
            repl[pos] = 0.0
        else:
            idx = min(max(total_starters - 1, 0), len(pool) - 1)
            repl[pos] = float(pool.loc[idx, "ros_points"])

    print(f"[info] Replacement levels: {repl}")
    return repl

def add_vorp(df: pd.DataFrame, repl: Dict[str, float]) -> pd.DataFrame:
    df = df.copy()
    df["vorp"] = df.apply(lambda r: float(r["ros_points"]) - float(repl.get(str(r["pos_primary"]), 0.0)), axis=1)
    return df

def select_starters_and_bench(team_df: pd.DataFrame, starters: Dict[str, int], flex: int, pos_set: set) -> Tuple[pd.DataFrame, pd.DataFrame, Dict[str, float]]:
    """
    Split a team into starters (by position + greedy FLEX) and bench.
    Return (starters_df, bench_df, worst_starter_vorp_by_pos).
    """
    starters_chunks = []
    remaining = team_df.sort_values("vorp", ascending=False).copy()
    worst_starter_vorp = {p: math.inf for p in pos_set}

    # lock positional starters
    for pos, cnt in starters.items():
        if cnt <= 0:
            continue
        pool = remaining[remaining.pos_primary == pos].head(cnt)
        starters_chunks.append(pool)
        if not pool.empty:
            worst_starter_vorp[pos] = float(pool["vorp"].min())
        remaining = remaining.drop(index=pool.index)

    # greedy FLEX from remaining RB/WR/TE
    if flex > 0:
        flex_pool = remaining[remaining.pos_primary.isin(["RB", "WR", "TE"])].sort_values("vorp", ascending=False).head(flex)
        starters_chunks.append(flex_pool)
        remaining = remaining.drop(index=flex_pool.index)

    starters_df = pd.concat(starters_chunks, ignore_index=True) if starters_chunks else team_df.iloc[0:0]
    bench_df = remaining.copy()
    return starters_df, bench_df, worst_starter_vorp

# -------------------------------
# Trade search
# -------------------------------

def find_trades(
    league_df: pd.DataFrame,
    team_name_map: Dict[str, str],
    starters: Dict[str, int],
    flex: int,
    threshold_sum: float = 1.0,
    per_team_top_bench: int = 6,
    min_each: float = 0.1,
    max_per_pair: int = 10,
    pos_set: set = None,
    allow_same_pos: bool = False,
    debug_near: int = 0,
) -> pd.DataFrame:
    if pos_set is None:
        pos_set = POS_BASE
    near_misses = []  # collect best failing candidates for debugging

    n_teams = league_df["team_key"].nunique()
    repl = compute_replacement_levels(league_df, starters, flex, n_teams, pos_set)
    df = add_vorp(league_df, repl)

    # Build per-team info
    team_keys = sorted(df["team_key"].unique())
    per_team = {}
    for tkey in team_keys:
        t_df = df[df.team_key == tkey].sort_values("vorp", ascending=False).reset_index(drop=True)
        s_df, b_df, worst = select_starters_and_bench(t_df, starters, flex, pos_set)
        per_team[tkey] = {"starters": s_df, "bench": b_df, "worst": worst}

    suggestions = []
    for a_key, b_key in itertools.combinations(team_keys, 2):
        a = per_team[a_key]
        b = per_team[b_key]

        a_bench = a["bench"][a["bench"].pos_primary.isin(pos_set)].sort_values("vorp", ascending=False).head(per_team_top_bench)
        b_bench = b["bench"][b["bench"].pos_primary.isin(pos_set)].sort_values("vorp", ascending=False).head(per_team_top_bench)

        if a_bench.empty or b_bench.empty:
            continue

        pair_added = 0
        for _, pa in a_bench.iterrows():
            for __, pb in b_bench.iterrows():
                if (pa["pos_primary"] == pb["pos_primary"]) and (not allow_same_pos):
                    continue  # skip same-position unless allowed

                # Team A receives pb
                a_worst = a["worst"].get(pb["pos_primary"], math.inf)
                gain_a = 0.0 if a_worst is math.inf else max(0.0, float(pb["vorp"]) - float(a_worst))

                # Team B receives pa
                b_worst = b["worst"].get(pa["pos_primary"], math.inf)
                gain_b = 0.0 if b_worst is math.inf else max(0.0, float(pa["vorp"]) - float(b_worst))

                total_gain = float(gain_a + gain_b)
                if (gain_a >= min_each) and (gain_b >= min_each) and (total_gain >= threshold_sum):
                    suggestions.append({
                        "team_a": team_name_map.get(a_key, a_key),
                        "give_a": pa["name"],
                        "pos_a": pa["pos_primary"],
                        "ros_a": round(float(pa["ros_points"]), 1),
                        "team_b": team_name_map.get(b_key, b_key),
                        "give_b": pb["name"],
                        "pos_b": pb["pos_primary"],
                        "ros_b": round(float(pb["ros_points"]), 1),
                        "delta_a": round(gain_a, 2),
                        "delta_b": round(gain_b, 2),
                        "delta_sum": round(total_gain, 2),
                    })
                    pair_added += 1
                    if pair_added >= max_per_pair:
                        break
                else:
                    # keep best failures for debug reporting
                    near_misses.append({
                        "team_a": team_name_map.get(a_key, a_key),
                        "give_a": pa["name"],
                        "pos_a": pa["pos_primary"],
                        "team_b": team_name_map.get(b_key, b_key),
                        "give_b": pb["name"],
                        "pos_b": pb["pos_primary"],
                        "delta_a": round(gain_a, 2),
                        "delta_b": round(gain_b, 2),
                        "delta_sum": round(total_gain, 2),
                    })
            if pair_added >= max_per_pair:
                break

    cols = ["team_a","give_a","pos_a","ros_a","team_b","give_b","pos_b","ros_b","delta_a","delta_b","delta_sum"]
    if not suggestions:
        if debug_near and not suggestions:
            try:
                dbg = pd.DataFrame(near_misses).sort_values(["delta_sum","delta_a","delta_b"], ascending=False).head(int(debug_near))
                if not dbg.empty:
                    print("\n[debug] Top near-miss pairs (not saved):")
                    print(dbg.to_string(index=False))
            except Exception:
                pass
        return pd.DataFrame(columns=cols)

    out = pd.DataFrame(suggestions).sort_values(["delta_sum","delta_a","delta_b"], ascending=False).reset_index(drop=True)
    if debug_near and not suggestions:
        try:
            dbg = pd.DataFrame(near_misses).sort_values(["delta_sum","delta_a","delta_b"], ascending=False).head(int(debug_near))
            if not dbg.empty:
                print("\n[debug] Top near-miss pairs (not saved):")
                print(dbg.to_string(index=False))
        except Exception:
            pass
    return out

# -------------------------------
# Main
# -------------------------------

def main():
    ap = argparse.ArgumentParser(description="Find mutually-beneficial 1-for-1 trades")
    ap.add_argument("--threshold-sum", type=float, default=1.0,
                    help="Minimum total gain (delta_a + delta_b) required (default: 1.0)")
    ap.add_argument("--min-each", type=float, default=0.1,
                    help="Minimum gain for each team (default: 0.1)")
    ap.add_argument("--top-bench", type=int, default=6,
                    help="How many bench players per team to consider (default: 6)")
    ap.add_argument("--max-per-team", type=int, default=10,
                    help="Max suggestions to keep per team pair (default: 10)")
    ap.add_argument("--allow-same-pos", action="store_true", help="Allow same-position swaps (default: off)")
    ap.add_argument("--include-kdef", action="store_true", help="Include K and DEF in trade pool (default: off)")
    ap.add_argument("--debug-near", type=int, default=0, help="Print this many top near-miss pairs if none pass thresholds")
    args = ap.parse_args()

    # Yahoo OAuth
    oauth = OAuth2(None, None, from_file="oauth2.json")
    if not oauth.token_is_valid():
        oauth.refresh_access_token()

    # League
    lg = get_league(oauth)

    pos_set = set(POS_BASE)
    if args.include_kdef:
        pos_set.update({"K","DEF"})

    # Load projections
    proj = pd.read_csv("projections.csv")
    proj = proj[proj["pos_primary"].isin(list(pos_set))].copy()
    proj["ros_points"] = pd.to_numeric(proj["ros_points"], errors="coerce").fillna(0.0)

    # Team names + keys
    team_name_map, team_keys = build_team_name_map_and_keys(lg, proj)

    # Starters & FLEX
    starters, flex = get_starters_and_flex(lg)

    # Find trades
    ideas = find_trades(
        proj,
        team_name_map=team_name_map,
        starters=starters,
        flex=flex,
        threshold_sum=args.threshold_sum,
        per_team_top_bench=args.top_bench,
        min_each=args.min_each,
        max_per_pair=args.max_per_team,
        pos_set=pos_set,
        allow_same_pos=args.allow_same_pos,
        debug_near=args.debug_near,
    )

    # Save + print
    ideas.to_csv("trade_ideas.csv", index=False)
    if ideas.empty:
        print("No mutually beneficial 1-for-1 trades found at the current threshold.")
        print("Wrote trade_ideas.csv (empty).")
    else:
        print(f"Wrote trade_ideas.csv with {len(ideas)} suggestions.")
        print("\nTop 10:\n")
        print(ideas.head(10).to_string(index=False))

if __name__ == "__main__":
    main()
