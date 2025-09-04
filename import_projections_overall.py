import io, re, unicodedata
import pandas as pd, requests
from rapidfuzz import fuzz, process
from yahoo_oauth import OAuth2
import yahoo_fantasy_api as yfa
from pathlib import Path

HEADERS = {"User-Agent": "league-projection-sync/1.0 (+personal use)"}
TIMEOUT = 25
SCORING = "PPR"
URL = f"https://www.fantasypros.com/nfl/projections/ros-overall.php?scoring={SCORING}&csv=1"

# ---------- normalization helpers ----------
def normalize_name(s: str) -> str:
    s = unicodedata.normalize("NFKD", str(s)).encode("ascii","ignore").decode("ascii")
    s = s.replace(".", " ")
    s = re.sub(r"\b(Jr|Sr|II|III|IV)\b", "", s, flags=re.I)
    s = re.sub(r"[^A-Za-z' -]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip().lower()
    return s

def strip_team_pos(s: str) -> str:
    s2 = str(s)
    s2 = re.sub(r"\s+\(([A-Z]{2,3})\s*-\s*(QB|RB|WR|TE|K|DST|DEF|D/ST)\)", "", s2)
    s2 = re.sub(r"\s+\b(QB|RB|WR|TE|K|DST|DEF|D/ST)\b$", "", s2)
    s2 = re.sub(r"\s+[A-Z]{2,3}$", "", s2)  # trailing team abbr
    return s2.strip()

def flatten_columns(df: pd.DataFrame) -> pd.DataFrame:
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = ["|".join([str(x).strip() for x in tup]) for tup in df.columns]
    else:
        df.columns = [str(c).strip() for c in df.columns]
    return df
# -------------------------------------------

def fetch_overall_table() -> pd.DataFrame:
    r = requests.get(URL, headers=HEADERS, timeout=TIMEOUT)
    r.raise_for_status()
    raw = r.content.decode("utf-8", errors="ignore")
    # Try with multi-level header first, then fallback
    for hdr in ([0,1],[0],None):
        try:
            tbls = pd.read_html(io.StringIO(raw), header=hdr)
            if tbls:
                return tbls[0]
        except Exception:
            continue
    raise RuntimeError("Could not parse FantasyPros overall ROS table.")

def extract_name_points(df: pd.DataFrame) -> pd.DataFrame:
    df = flatten_columns(df)
    # choose columns
    name_col = next((c for c in ["Player","PLAYER","player","Name","Unnamed: 0_level_0|Player"] if c in df.columns), df.columns[0])
    pts_col = None
    for c in df.columns:
        if "fpts" in c.lower() or "fantasy points" in c.lower():
            pts_col = c; break
    if pts_col is None:
        nums = [c for c in df.columns if pd.api.types.is_numeric_dtype(df[c])]
        pts_col = nums[-1] if nums else None
    if pts_col is None:
        raise RuntimeError("No points column in overall table.")

    tmp = df[[name_col, pts_col]].copy()
    tmp = tmp[tmp[name_col].notna()]
    tmp[pts_col] = pd.to_numeric(tmp[pts_col], errors="coerce")
    tmp = tmp[tmp[pts_col].notna()]

    tmp.rename(columns={name_col:"player_raw", pts_col:"ros_points"}, inplace=True)
    tmp["name_base"] = tmp["player_raw"].map(strip_team_pos)
    tmp["name_norm"] = tmp["name_base"].map(normalize_name)

    # Keep only name -> points
    return tmp[["name_norm","ros_points"]].drop_duplicates("name_norm")

def get_roster(oauth):
    lid = Path("LEAGUE_ID.txt").read_text().strip()
    lg = yfa.League(oauth, lid)
    rows = []
    for team_key in lg.teams():
        team = yfa.Team(oauth, team_key)
        for p in team.roster():
            name = p.get("name") or p.get("name_full") or ""
            # choose a primary position from eligibility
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

def merge_name_only(roster_df: pd.DataFrame, fpros_df: pd.DataFrame) -> pd.DataFrame:
    # direct name join
    merged = roster_df.merge(fpros_df, on="name_norm", how="left")

    # fuzzy fill misses
    miss_idx = merged[merged["ros_points"].isna()].index.tolist()
    if miss_idx:
        to_pts = dict(zip(fpros_df["name_norm"], fpros_df["ros_points"]))
        pool = list(to_pts.keys())
        for idx in miss_idx:
            q = merged.at[idx, "name_norm"]
            got = process.extractOne(q, pool, scorer=fuzz.token_sort_ratio)
            if got and got[1] >= 92:
                merged.at[idx, "ros_points"] = to_pts.get(got[0])

    merged["ros_points"] = merged["ros_points"].fillna(0.0)
    return merged

def main():
    oauth = OAuth2(None, None, from_file="oauth2.json")
    if not oauth.token_is_valid():
        oauth.refresh_access_token()

    roster = get_roster(oauth)
    overall = fetch_overall_table()
    over_np = extract_name_points(overall)
    merged = merge_name_only(roster, over_np)

    out = merged[["player_id","name","pos_primary","team_key","ros_points"]].copy()
    out.to_csv("projections.csv", index=False)
    print("Wrote projections.csv (name-only merge).")

    # quick sanity report
    nz = out[out.ros_points > 0]
    print("Non-zero counts by pos_primary:")
    print(nz.groupby("pos_primary")["player_id"].count().to_dict())

if __name__ == "__main__":
    main()
