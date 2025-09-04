import io, re, unicodedata
from pathlib import Path

import pandas as pd
import requests
from rapidfuzz import fuzz, process
from yahoo_oauth import OAuth2
import yahoo_fantasy_api as yfa

SCORING = "PPR"
FPROS_ROS = {
    "QB":  f"https://www.fantasypros.com/nfl/projections/ros-qb.php?scoring={SCORING}&csv=1",
    "RB":  f"https://www.fantasypros.com/nfl/projections/ros-rb.php?scoring={SCORING}&csv=1",
    "WR":  f"https://www.fantasypros.com/nfl/projections/ros-wr.php?scoring={SCORING}&csv=1",
    "TE":  f"https://www.fantasypros.com/nfl/projections/ros-te.php?scoring={SCORING}&csv=1",
    "K":   f"https://www.fantasypros.com/nfl/projections/ros-k.php?scoring={SCORING}&csv=1",
    "DEF": f"https://www.fantasypros.com/nfl/projections/ros-dst.php?scoring={SCORING}&csv=1",
}
TIMEOUT = 20
HEADERS = {"User-Agent": "league-projection-sync/1.0 (+personal use)"}

def normalize_name(s: str) -> str:
    if not s: return ""
    s = unicodedata.normalize("NFKD", s).encode("ascii","ignore").decode("ascii")
    s = s.replace(".", " ")
    s = re.sub(r"\b(Jr|Sr|II|III|IV)\b", "", s, flags=re.I)
    s = re.sub(r"[^A-Za-z' -]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip().lower()
    return s

def flatten_columns(df: pd.DataFrame) -> pd.DataFrame:
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = ["|".join([str(x).strip() for x in tup]) for tup in df.columns]
    else:
        df.columns = [str(c).strip() for c in df.columns]
    return df

def looks_like_pos(df: pd.DataFrame, pos: str) -> bool:
    """Heuristics on columns to decide if a table is for the given position."""
    cols = {c.lower() for c in df.columns}
    joined = " ".join(cols)
    if pos == "QB":
        return "passing|att" in joined or "passing" in joined
    if pos == "RB":
        # rushing heavy, may include some receiving
        return ("rushing|att" in joined or "rushing" in joined) and ("passing" not in joined or "passing|att" not in joined)
    if pos in ("WR","TE"):
        return "receiving|rec" in joined or "receiving" in joined
    if pos == "K":
        return "fgm" in joined or "fga" in joined or "xp" in joined or "kicking" in joined
    if pos == "DEF":
        return "sacks" in joined or "int" in joined or "defense" in joined or "dst" in joined
    return False

def fetch_fpros_table_for_pos(pos: str, url: str) -> pd.DataFrame:
    """Fetch the FP page and return the table that matches the requested position."""
    r = requests.get(url, headers=HEADERS, timeout=TIMEOUT)
    r.raise_for_status()
    raw = r.content.decode("utf-8", errors="ignore")
    # HTML despite csv=1—parse all tables, with a MultiIndex header attempt first
    tables = pd.read_html(io.StringIO(raw), header=[0,1])
    if not tables:
        tables = pd.read_html(io.StringIO(raw))
    picked = None
    for t in tables:
        t = flatten_columns(t)
        # must have a player-like column
        if not any(col.lower().endswith("player") or col.lower() in {"player","dst","defense","team"} for col in t.columns):
            continue
        if looks_like_pos(t, pos):
            picked = t
            break
    # fallback: first table with a Player-like column
    if picked is None:
        for t in tables:
            t = flatten_columns(t)
            if any(col.lower().endswith("player") or col.lower() in {"player","dst","defense","team"} for col in t.columns):
                picked = t
                break
    if picked is None:
        raise ValueError("No usable table found.")
    return flatten_columns(picked)

def pick_columns(df: pd.DataFrame) -> tuple[str, str]:
    # name col
    name_col = None
    for c in df.columns:
        cl = c.lower()
        if cl.endswith("player") or cl in {"player","dst","defense","team"}:
            name_col = c; break
    if name_col is None:
        raise ValueError(f"No player name column (cols={list(df.columns)[:10]}...)")
    # points col
    pts_col = None
    for c in df.columns:
        cl = c.lower()
        if cl.endswith("fpts") or "fantasy points" in cl or cl == "fpts":
            pts_col = c; break
    if pts_col is None:
        for c in reversed(df.columns.tolist()):
            if pd.api.types.is_numeric_dtype(df[c]):
                pts_col = c; break
    if pts_col is None:
        raise ValueError("No points column found.")
    return name_col, pts_col

def load_all_fpros() -> pd.DataFrame:
    frames = []
    for pos, url in FPROS_ROS.items():
        try:
            df = fetch_fpros_table_for_pos(pos, url)
            name_col, pts_col = pick_columns(df)
            tmp = df[[name_col, pts_col]].copy()
            tmp = tmp[tmp[name_col].notna()]
            tmp[pts_col] = pd.to_numeric(tmp[pts_col], errors="coerce")
            tmp = tmp[tmp[pts_col].notna()]
            tmp.columns = ["player_raw", "ros_points"]
            tmp["pos"] = pos

            base = tmp["player_raw"].astype(str)
            if pos == "DEF":
                base = base.str.replace(r"\s+(DST|DEF|D/ST)$", "", regex=True)
            else:
                base = base.str.replace(r"\s+[A-Z]{2,3}$", "", regex=True)

            tmp["name_base"] = base.str.strip()
            tmp["name_norm"] = tmp["name_base"].apply(normalize_name)
            frames.append(tmp[["name_norm","pos","ros_points"]])
        except Exception as e:
            print(f"[warn] Failed to load {pos} from FantasyPros: {e}")
    if not frames:
        raise RuntimeError("Failed to fetch any FantasyPros projections.")
    return pd.concat(frames, ignore_index=True)

def get_league_and_roster(oauth):
    # Resolve league via LEAGUE_ID.txt (already created) to avoid Yahoo 403s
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
                "pos": pos,
                "name_norm": normalize_name(name),
            })
    return lg, pd.DataFrame(rows)

def merge_projections(roster_df: pd.DataFrame, fpros_df: pd.DataFrame) -> pd.DataFrame:
    merged = roster_df.merge(fpros_df, on=["name_norm","pos"], how="left")
    # fuzzy leftovers
    miss = merged[merged["ros_points"].isna()].copy()
    if not miss.empty:
        for pos in miss["pos"].unique():
            pool = fpros_df[fpros_df["pos"]==pos]
            names = pool["name_norm"].tolist()
            to_pts = dict(zip(pool["name_norm"], pool["ros_points"]))
            for idx, row in miss[miss["pos"]==pos].iterrows():
                q = row["name_norm"]
                got = process.extractOne(q, names, scorer=fuzz.token_sort_ratio)
                if got and got[1] >= 92:
                    merged.loc[idx, "ros_points"] = to_pts.get(got[0])
    merged["ros_points"] = merged["ros_points"].fillna(0.0)
    return merged

def main():
    oauth = OAuth2(None, None, from_file="oauth2.json")
    if not oauth.token_is_valid():
        oauth.refresh_access_token()
    _, roster_df = get_league_and_roster(oauth)
    print("Fetching FantasyPros ROS projections ...")
    fpros_df = load_all_fpros()
    merged = merge_projections(roster_df, fpros_df)
    out = merged[["player_id","name","pos","team_key","ros_points"]].copy()
    out.rename(columns={"pos":"pos_primary"}, inplace=True)
    out.to_csv("projections.csv", index=False)
    print("Wrote projections.csv with merged ROS points from FantasyPros.")
if __name__ == "__main__":
    main()
