import sys, math, csv, os
from collections import defaultdict
import pandas as pd
from yahoo_oauth import OAuth2
import yahoo_fantasy_api as yfa

# ======= Tunables =======
WEIGHTS = {"WR": 1.00, "RB": 0.90, "QB": 0.55, "TE": 0.55}  # leverage by position (1-QB PPR-ish)
BENCH_BUFFER = {"QB":2, "RB":4, "WR":4, "TE":2}             # how deep replacement goes
FLEX_SET = {"RB","WR","TE"}                                  # FLEX eligible positions
# Fallback ROS projections if CSV missing (very conservative ballparks)
FALLBACK = {"QB": 290.0, "RB": 175.0, "WR": 190.0, "TE": 135.0, "K": 110.0, "DEF": 105.0}
# ========================


def build_team_name_map(lg):
    """
    Build {team_key: team_name} from league standings, with robust parsing.
    Falls back to {} if structure changes; callers should default to team_key.
    """
    mapping = {}
    try:
        st = lg.standings()  # structure varies by version
        def walk(obj):
            if isinstance(obj, dict):
                # typical keys: 'team_key', 'name'/'nickname'
                if 'team_key' in obj and any(k in obj for k in ('name','nickname','team_name')):
                    name = obj.get('name') or obj.get('nickname') or obj.get('team_name') or obj['team_key']
                    mapping[obj['team_key']] = name
                for v in obj.values():
                    walk(v)
            elif isinstance(obj, list):
                for v in obj:
                    walk(v)
        walk(st)
    except Exception:
        pass
    return mapping


def load_oauth():
    oauth = OAuth2(None, None, from_file="oauth2.json")
    if not oauth.token_is_valid():
        oauth.refresh_access_token()
    return oauth

def get_league(oauth):
    import os
    import yahoo_fantasy_api as yfa
    from pathlib import Path
    # Try normal path first; if Yahoo returns Forbidden, fall back to saved league id.
    gm = yfa.Game(oauth, 'nfl')
    league_id = None
    try:
        lids = gm.league_ids()
        if lids:
            league_id = lids[0]
    except Exception as e:
        # Fallback to local file if present
        cfg = Path("LEAGUE_ID.txt")
        if cfg.exists():
            league_id = cfg.read_text().strip()
        else:
            raise RuntimeError(f"Yahoo blocked league_ids() and no LEAGUE_ID.txt found. Create LEAGUE_ID.txt with your id. Original error: {e}")
    if not league_id:
        # final fallback: env var
        league_id = os.environ.get("YAHOO_LEAGUE_ID")
    if not league_id:
        raise RuntimeError("Could not resolve a league id. Put it in LEAGUE_ID.txt or set YAHOO_LEAGUE_ID.")
    return yfa.League(oauth, league_id)
    import os
    import yahoo_fantasy_api as yfa
    from pathlib import Path
    # Try normal path first; if Yahoo returns Forbidden, fall back to saved league id.
    gm = yfa.Game(oauth, 'nfl')
    league_id = None
    try:
        lids = gm.league_ids()
        if lids:
            league_id = lids[0]
    except Exception as e:
        # Fallback to local file if present
        cfg = Path("LEAGUE_ID.txt")
        if cfg.exists():
            league_id = cfg.read_text().strip()
        else:
            raise RuntimeError(f"Yahoo blocked league_ids() and no LEAGUE_ID.txt found. Create LEAGUE_ID.txt with your id. Original error: {e}")
    if not league_id:
        # final fallback: env var
        league_id = os.environ.get("YAHOO_LEAGUE_ID")
    if not league_id:
        raise RuntimeError("Could not resolve a league id. Put it in LEAGUE_ID.txt or set YAHOO_LEAGUE_ID.")
    return yfa.League(oauth, league_id)
    gm = yfa.Game(oauth, 'nfl')
    lids = gm.league_ids()
    if not lids:
        print("No NFL leagues found.")
        sys.exit(1)
    return yfa.League(oauth, lids[0])

def team_name_DEPRECATED(oauth, team_key):
    t = yfa.Team(oauth, team_key).team_info()
    return t.get("name") or t.get("team_name") or t.get("nickname") or team_key

def gather_players(oauth, lg):
    players = []
    for tk in lg.teams():
        roster = yfa.Team(oauth, tk).roster()
        for p in roster:
            pid = p.get("player_id","")
            name = p.get("name") or p.get("name_full") or "Unknown"
            elig = p.get("eligible_positions") or []
            pos = None
            # choose a primary pos we care about
            for e in elig:
                if e in ["QB","RB","WR","TE","K","DEF"]:
                    pos = e; break
            pos = pos or (p.get("position_type") or "WR")
            players.append({
                "team_key": tk,
                "player_id": pid,
                "name": name,
                "pos": pos,
                "elig": elig
            })
    return pd.DataFrame(players)

def load_projections(df_players):
    # If projections.csv exists and has player_id with ros_points, use it
    proj_map = {}
    if os.path.exists("projections.csv"):
        try:
            csvdf = pd.read_csv("projections.csv")
            if "player_id" in csvdf.columns:
                for _, r in csvdf.iterrows():
                    pid = str(r.get("player_id","")).strip()
                    val = r.get("ros_points", "")
                    if pid and val != "" and not pd.isna(val):
                        try:
                            proj_map[pid] = float(val)
                        except:
                            pass
        except Exception as e:
            print(f"Warning: failed to read projections.csv: {e}")
    # Fill df with proj points; fallback by pos
    proj = []
    for _, r in df_players.iterrows():
        pid = str(r["player_id"])
        pos = r["pos"]
        pts = proj_map.get(pid, FALLBACK.get(pos, 150.0))
        proj.append(pts)
    out = df_players.copy()
    out["proj_ros"] = proj
    return out

def compute_replacement_baselines(df_all, num_teams, starters_conf):
    """
    starters_conf: dict of required starters per position (e.g., {"QB":1,"RB":2,"WR":2,"TE":1})
    """
    baselines = {}
    for pos in ["QB","RB","WR","TE"]:
        start = starters_conf.get(pos, 0)
        if start == 0:
            baselines[pos] = 0.0
            continue
        buf = BENCH_BUFFER.get(pos, 0)
        n = start * num_teams + buf
        pool = df_all[df_all["pos"]==pos].sort_values("proj_ros", ascending=False)
        if len(pool)==0:
            baselines[pos]=0.0
        else:
            baselines[pos] = float(pool.iloc[min(n-1, len(pool)-1)]["proj_ros"])
    # K/DEF rarely matter for power scores; set to pool baselines but we won't weight them
    for pos in ["K","DEF"]:
        pool = df_all[df_all["pos"]==pos].sort_values("proj_ros", ascending=False)
        baselines[pos] = float(pool.iloc[min(len(pool)-1, max(0,len(pool)-1))]["proj_ros"]) if len(pool) else 0.0
    return baselines

def optimize_lineup(team_df, starters_conf, flex_slots=1):
    """
    Greedy optimizer: fill QB/RB/WR/TE, then FLEX (best of remaining RB/WR/TE).
    Returns dict pos->list of rows used and total projected points.
    """
    used = set()
    lineup = {k:[] for k in ["QB","RB","WR","TE","FLEX"]}
    # helper
    def take(pos, cnt):
        if cnt<=0: return
        pool = team_df[(team_df["pos"]==pos) & (~team_df.index.isin(used))].sort_values("proj_ros", ascending=False)
        for idx, row in pool.head(cnt).iterrows():
            lineup[pos].append(row)
            used.add(idx)
    # fill fixed slots
    for pos in ["QB","RB","WR","TE"]:
        take(pos, starters_conf.get(pos,0))
    # fill FLEX
    flex_pool = team_df[(~team_df.index.isin(used)) & (team_df["pos"].isin(FLEX_SET))].sort_values("proj_ros", ascending=False)
    for idx, row in flex_pool.head(max(0, flex_slots)).iterrows():
        lineup["FLEX"].append(row); used.add(idx)
    total = 0.0
    for pos in lineup:
        total += sum(r["proj_ros"] for _, r in pd.DataFrame(lineup[pos]).iterrows()) if len(lineup[pos]) else 0.0
    return lineup, total

def team_scores(df_all, num_teams, starters_conf, flex_slots):
    # baselines for VORP
    baselines = compute_replacement_baselines(df_all, num_teams, starters_conf)

    results = []
    for tk, tdf in df_all.groupby("team_key"):
        lineup, _ = optimize_lineup(tdf, starters_conf, flex_slots)
        # compute positional sums in VORP terms
        pos_vorp = defaultdict(float)
        def add_list(pos_key, rows):
            for _, r in pd.DataFrame(rows).iterrows():
                pos = r["pos"]
                base = baselines.get(pos, 0.0)
                vorp = max(0.0, r["proj_ros"] - base)
                pos_vorp[pos] += vorp
        for pos in ["QB","RB","WR","TE","FLEX"]:
            add_list(pos, lineup[pos])
        # weighted score
        score = (WEIGHTS["WR"]*pos_vorp["WR"] +
                 WEIGHTS["RB"]*pos_vorp["RB"] +
                 WEIGHTS["QB"]*pos_vorp["QB"] +
                 WEIGHTS["TE"]*pos_vorp["TE"])
        results.append({
            "team_key": tk,
            "score": round(score,2),
            "WR_vorp": round(pos_vorp["WR"],2),
            "RB_vorp": round(pos_vorp["RB"],2),
            "QB_vorp": round(pos_vorp["QB"],2),
            "TE_vorp": round(pos_vorp["TE"],2)
        })
    return pd.DataFrame(results), baselines

def main():
    oauth = load_oauth()
    lg = get_league(oauth)
    team_keys = lg.teams()
    num_teams = len(team_keys)

    # derive starter counts from league settings if available; fallback to common 1QB/2RB/2WR/1TE/1FLEX
    starters_conf = {"QB":1, "RB":2, "WR":2, "TE":1}
    flex_slots = 1
    try:
        pos = lg.positions()  # list like [{'position':'QB','count':1}, ...]
        # positions can include 'W/R/T' for flex
        for slot in pos:
            p = slot.get("position")
            c = int(slot.get("count", 0))
            if p in ["QB","RB","WR","TE"]:
                starters_conf[p] = c
            elif p in ["W/R/T","W/T","W/R","R/W/T"]:
                flex_slots = c
    except Exception:
        pass

    # gather players and load projections/fallback
    df_players = gather_players(oauth, lg)
    df_all = load_projections(df_players)

    # compute scores
    scores_df, baselines = team_scores(df_all, num_teams, starters_conf, flex_slots)

    # pretty print with team names
    name_map = build_team_name_map(lg)
    scores_df["team"] = scores_df["team_key"].map(name_map)
    scores_df = scores_df.sort_values("score", ascending=False)
    cols = ["team","score","WR_vorp","RB_vorp","QB_vorp","TE_vorp","team_key"]
    print("\n=== POWER RANKINGS (ROS, VORP-weighted) ===")
    print(scores_df[cols].to_string(index=False))

    # save to CSV
    scores_df[cols].to_csv("power_rankings.csv", index=False)
    print("\nSaved: power_rankings.csv")
    print("\nBaselines (replacement level, ROS pts):", {k: round(v,1) for k,v in baselines.items()})
    print("Starters:", starters_conf, "FLEX slots:", flex_slots)

if __name__ == "__main__":
    main()
