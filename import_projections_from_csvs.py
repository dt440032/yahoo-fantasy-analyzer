import re, unicodedata
from pathlib import Path
import pandas as pd
from rapidfuzz import fuzz, process
from yahoo_oauth import OAuth2
import yahoo_fantasy_api as yfa

CSV_FILES = {
    "QB":  "data/fpros/ros_qb.csv",
    "RB":  "data/fpros/ros_rb.csv",
    "WR":  "data/fpros/ros_wr.csv",
    "TE":  "data/fpros/ros_te.csv",
    "K":   "data/fpros/ros_k.csv",
    "DEF": "data/fpros/ros_dst.csv",
}

def normalize_name(s: str) -> str:
    s = unicodedata.normalize("NFKD", str(s)).encode("ascii","ignore").decode("ascii")
    s = s.replace(".", " ")
    s = re.sub(r"\b(Jr|Sr|II|III|IV)\b", "", s, flags=re.I)
    s = re.sub(r"[^A-Za-z' -]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip().lower()
    return s

def get_league_and_roster(oauth):
    lid = Path("LEAGUE_ID.txt").read_text().strip()
    lg = yfa.League(oauth, lid)
    rows = []
    for team_key in lg.teams():
        team = yfa.Team(oauth, team_key)
        for p in team.roster():
            name = p.get("name") or p.get("name_full") or ""
            elig = p.get("eligible_positions") or []
            pos = None
            for e in elig:
                if e in ["QB","RB","WR","TE","K","DEF"]:
                    pos = e; break
            pos = pos or (p.get("position_type") or "WR")
            rows.append({
                "team_key": team_key,
                "player_id": str(p.get("player_id","")),
                "name": name,
                "pos_primary": pos,
                "name_norm": normalize_name(name),
            })
    return lg, pd.DataFrame(rows)

def read_any_fp_csv(path: str, pos: str) -> pd.DataFrame:
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"Missing {path}. Did you download the CSV from the page’s CSV button?")
    df = pd.read_csv(p)
    # find player column
    name_col = None
    for cand in ["Player","PLAYER","player","DST","Defense","Team"]:
        if cand in df.columns:
            name_col = cand; break
    if name_col is None:
        name_col = df.columns[0]
    # find points column
    pts_col = None
    for cand in df.columns:
        if "fpts" in str(cand).lower() or "fantasy points" in str(cand).lower():
            pts_col = cand; break
    if pts_col is None:
        # fallback: last numeric column
        nums = [c for c in df.columns if pd.api.types.is_numeric_dtype(df[c])]
        if nums: pts_col = nums[-1]
    if pts_col is None:
        raise RuntimeError(f"Could not find points column in {path}. Columns: {list(df.columns)[:10]}")

    out = df[[name_col, pts_col]].copy()
    out = out[out[name_col].notna()]
    out[pts_col] = pd.to_numeric(out[pts_col], errors="coerce")
    out = out[out[pts_col].notna()]

    def strip_team_pos(s: str):
        s2 = str(s)
        s2 = re.sub(r"\s+\b(QB|RB|WR|TE|K|DST|DEF|D/ST)\b$", "", s2)
        s2 = re.sub(r"\s+\(([A-Z]{2,3})\s*-\s*(QB|RB|WR|TE|K|DST|DEF|D/ST)\)", "", s2)
        s2 = re.sub(r"\s+[A-Z]{2,3}$", "", s2)  # trailing team abbr
        return s2.strip()

    out.rename(columns={name_col:"player_raw", pts_col:"ros_points"}, inplace=True)
    out["name_norm"] = out["player_raw"].map(strip_team_pos).map(normalize_name)
    out["pos"] = pos
    out = out.drop_duplicates(subset=["name_norm","pos"])
    return out[["name_norm","pos","ros_points"]]

def load_all_from_files() -> pd.DataFrame:
    frames = []
    for pos, path in CSV_FILES.items():
        frames.append(read_any_fp_csv(path, pos))
    return pd.concat(frames, ignore_index=True)

def merge_by_name_and_pos(roster_df: pd.DataFrame, fpros_df: pd.DataFrame) -> pd.DataFrame:
    base = roster_df.merge(fpros_df.rename(columns={"pos":"pos_primary"}),
                           on=["name_norm","pos_primary"], how="left")
    # Fuzzy fill misses within same position
    miss_idx = base[base["ros_points"].isna()].index.tolist()
    if miss_idx:
        for pos in ["QB","RB","WR","TE","K","DEF"]:
            miss_pos = base.loc[miss_idx]
            miss_pos = miss_pos[miss_pos["pos_primary"]==pos]
            if miss_pos.empty: continue
            pool = fpros_df[fpros_df["pos"]==pos]
            to_pts = dict(zip(pool["name_norm"], pool["ros_points"]))
            keys = list(to_pts.keys())
            for idx, row in miss_pos.iterrows():
                q = row["name_norm"]
                got = process.extractOne(q, keys, scorer=fuzz.token_sort_ratio)
                if got and got[1] >= 92:
                    base.at[idx, "ros_points"] = to_pts.get(got[0])
    base["ros_points"] = base["ros_points"].fillna(0.0)
    return base

def main():
    oauth = OAuth2(None, None, from_file="oauth2.json")
    if not oauth.token_is_valid():
        oauth.refresh_access_token()

    _, roster = get_league_and_roster(oauth)
    fpros = load_all_from_files()
    merged = merge_by_name_and_pos(roster, fpros)

    out = merged[["player_id","name","pos_primary","team_key","ros_points"]].copy()
    out.to_csv("projections.csv", index=False)
    print("✅ Wrote projections.csv from local FantasyPros CSVs.")

    nz = out[out.ros_points>0]
    print("Non-zero counts:", nz.groupby("pos_primary")["player_id"].count().to_dict())

if __name__ == "__main__":
    main()
