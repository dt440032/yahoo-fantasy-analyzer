import io, re, unicodedata
from pathlib import Path
import pandas as pd, requests
from rapidfuzz import fuzz, process
from yahoo_oauth import OAuth2
import yahoo_fantasy_api as yfa

HEADERS = {"User-Agent": "league-projection-sync/1.0 (+personal use)"}
TIMEOUT = 25
SCORING = "PPR"

URLS = {
    "QB":  f"https://www.fantasypros.com/nfl/projections/ros-qb.php?scoring={SCORING}&csv=1",
    "RB":  f"https://www.fantasypros.com/nfl/projections/ros-rb.php?scoring={SCORING}&csv=1",
    "WR":  f"https://www.fantasypros.com/nfl/projections/ros-wr.php?scoring={SCORING}&csv=1",
    "TE":  f"https://www.fantasypros.com/nfl/projections/ros-te.php?scoring={SCORING}&csv=1",
    "K":   f"https://www.fantasypros.com/nfl/projections/ros-k.php?scoring={SCORING}&csv=1",
    "DEF": f"https://www.fantasypros.com/nfl/projections/ros-dst.php?scoring={SCORING}&csv=1",
}

def normalize_name(s: str) -> str:
    s = unicodedata.normalize("NFKD", str(s)).encode("ascii","ignore").decode("ascii")
    s = s.replace(".", " ")
    s = re.sub(r"\b(Jr|Sr|II|III|IV)\b", "", s, flags=re.I)
    s = re.sub(r"[^A-Za-z' -]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip().lower()
    return s

def strip_team_pos(s: str) -> str:
    s2 = str(s)
    s2 = re.sub(r"\s+\b(QB|RB|WR|TE|K|DST|DEF|D/ST)\b$", "", s2)
    s2 = re.sub(r"\s+\(([A-Z]{2,3})\s*-\s*(QB|RB|WR|TE|K|DST|DEF|D/ST)\)", "", s2)
    s2 = re.sub(r"\s+(DST|DEF|D/ST)$", "", s2)
    s2 = re.sub(r"\s+[A-Z]{2,3}$", "", s2)
    return s2.strip()

def flatten_columns(df: pd.DataFrame) -> pd.DataFrame:
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = ["|".join([str(x).strip() for x in tup]) for tup in df.columns]
    else:
        df.columns = [str(c).strip() for c in df.columns]
    return df

def read_fpros_table(url: str) -> pd.DataFrame:
    r = requests.get(url, headers=HEADERS, timeout=TIMEOUT)
    r.raise_for_status()
    raw = r.content.decode("utf-8", errors="ignore")
    # Try various header configs to be resilient
    for hdr in ([0,1],[0],None):
        try:
            t = pd.read_html(io.StringIO(raw), header=hdr)
            if t: return t[0]
        except Exception:
            continue
    raise RuntimeError(f"Could not parse table: {url}")

def extract_name_points(df: pd.DataFrame, pos: str) -> pd.DataFrame:
    df = flatten_columns(df)
    # choose a name column
    name_col = None
    for cand in ["Player","PLAYER","player","DST","Defense","Team","Unnamed: 0_level_0|Player"]:
        if cand in df.columns:
            name_col = cand; break
    if not name_col:
        # take the first col as a last resort
        name_col = df.columns[0]

    # points column: prefer FPTS-like, else last numeric
    pts_col = None
    for c in df.columns:
        if "fpts" in c.lower() or "fantasy points" in c.lower():
            pts_col = c; break
    if pts_col is None:
        nums = [c for c in df.columns if pd.api.types.is_numeric_dtype(df[c])]
        pts_col = nums[-1] if nums else None
    if pts_col is None:
        raise RuntimeError(f"No points column in table for {pos}")

    tmp = df[[name_col, pts_col]].copy()
    tmp = tmp[tmp[name_col].notna()]
    tmp[pts_col] = pd.to_numeric(tmp[pts_col], errors="coerce")
    tmp = tmp[tmp[pts_col].notna()]

    # clean names
    tmp.rename(columns={name_col:"player_raw", pts_col:"ros_points"}, inplace=True)
    tmp["name_base"] = tmp["player_raw"].map(strip_team_pos)

    if pos == "DEF":
        # FP uses "San Francisco 49ers", Yahoo often "San Francisco" or "San Francisco 49ers"
        # Create two normalized keys: full and city-only
        tmp["name_norm_full"] = tmp["name_base"].map(normalize_name)
        tmp["city_only"] = tmp["name_base"].str.split().str[0].fillna("")
        tmp["name_norm_city"] = tmp["city_only"].map(normalize_name)
        out = tmp[["name_norm_full","name_norm_city","ros_points"]].copy()
        out = out.drop_duplicates(subset=["name_norm_full","name_norm_city"])
        out["pos"] = pos
        return out
    else:
        tmp["name_norm"] = tmp["name_base"].map(normalize_name)
        out = tmp[["name_norm","ros_points"]].drop_duplicates("name_norm")
        out["pos"] = pos
        return out

def fetch_all_positions() -> pd.DataFrame:
    frames = []
    for pos, url in URLS.items():
        df = read_fpros_table(url)
        frames.append(extract_name_points(df, pos))
    # unify columns
    # For DEF we have dual keys; we’ll pivot into a single name_norm column with duplicates to widen match chance
    normed = []
    for df in frames:
        if "name_norm" in df.columns:
            normed.append(df[["pos","name_norm","ros_points"]])
        else:
            # DEF dual keys → two rows per defense
            a = df.rename(columns={"name_norm_full":"name_norm"})[["pos","name_norm","ros_points"]]
            b = df.rename(columns={"name_norm_city":"name_norm"})[["pos","name_norm","ros_points"]]
            normed.append(pd.concat([a,b], ignore_index=True))
    return pd.concat(normed, ignore_index=True)

def get_roster_df(oauth):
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
    return pd.DataFrame(rows)

def merge_by_name_and_pos(roster_df: pd.DataFrame, fpros_df: pd.DataFrame) -> pd.DataFrame:
    # direct join by both name & position
    base = roster_df.merge(fpros_df.rename(columns={"pos":"pos_primary"}), on=["name_norm","pos_primary"], how="left")

    # Fuzzy for misses (within same position only)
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

    roster = get_roster_df(oauth)
    fpros = fetch_all_positions()
    merged = merge_by_name_and_pos(roster, fpros)

    out = merged[["player_id","name","pos_primary","team_key","ros_points"]].copy()
    out.to_csv("projections.csv", index=False)
    print("Wrote projections.csv (per-position merge).")

    nz = out[out.ros_points > 0]
    print("Non-zero counts by pos_primary:", nz.groupby("pos_primary")["player_id"].count().to_dict())

if __name__ == "__main__":
    main()
