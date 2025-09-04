import os
import numpy as np
import pandas as pd
import streamlit as st

st.set_page_config(page_title="Yahoo League Analyzer", layout="wide")

@st.cache_data
def load_power():
    return pd.read_csv("power_rankings.csv")

@st.cache_data
def load_proj():
    return pd.read_csv("projections.csv")

@st.cache_data
def load_trades():
    p = "trade_ideas.csv"
    if os.path.exists(p):
        return pd.read_csv(p)
    return pd.DataFrame(columns=["team_a","give_a","pos_a","ros_a","team_b","give_b","pos_b","ros_b","delta_a","delta_b","delta_sum"])

def load_baselines():
    df = load_proj()
    baselines = {}
    # replacement ≈ 12th QB, 24th RB/WR, 12th TE/K/DEF in your league
    ranks = {"QB":12,"RB":24,"WR":24,"TE":12,"K":12,"DEF":12}
    for pos, rank in ranks.items():
        pool = df[df["pos_primary"]==pos].sort_values("ros_points", ascending=False)
        baselines[pos] = float(pool.iloc[rank-1]["ros_points"]) if len(pool) >= rank else 0.0
    return baselines

def vorp_df(proj, baselines):
    proj = proj.copy()
    proj["VORP"] = proj.apply(lambda r: r["ros_points"] - baselines.get(r["pos_primary"], 0.0), axis=1)
    return proj

def main():
    st.title("🏈 Yahoo Fantasy League Analyzer")
    st.caption("Power rankings, ROS value, and trade ideas from your latest projections.")

    try:
        pr = load_power()
        proj = load_proj()
    except Exception as e:
        st.error(f"Could not load CSVs: {e}")
        st.stop()

    baselines = load_baselines()
    with st.sidebar:
        st.header("Downloads")
        st.download_button("power_rankings.csv", pr.to_csv(index=False).encode(), "power_rankings.csv")
        st.download_button("projections.csv", proj.to_csv(index=False).encode(), "projections.csv")
        trades = load_trades()
        st.download_button("trade_ideas.csv", trades.to_csv(index=False).encode(), "trade_ideas.csv")
        st.header("Baselines (ROS pts)")
        for k in ["QB","RB","WR","TE","K","DEF"]:
            st.write(f"**{k}**: {baselines.get(k,0.0):.1f}")

    tab1, tab2 = st.tabs(["Power Rankings", "Trade Machine"])

    with tab1:
        st.subheader("Power Rankings (ROS, VORP-weighted)")
        show = pr.copy()
        for col in ["score","WR_vorp","RB_vorp","QB_vorp","TE_vorp"]:
            if col in show.columns: show[col] = show[col].round(2)
        st.dataframe(show[["team","score","WR_vorp","RB_vorp","QB_vorp","TE_vorp"]],
                     width='stretch')

        st.subheader("Team breakdown")
        teams = pr["team"].tolist()
        team = st.selectbox("Choose a team", teams, index=0)
        team_key = pr.loc[pr["team"]==team, "team_key"].iloc[0]
        team_proj = proj[proj["team_key"]==team_key].copy()
        team_proj = vorp_df(team_proj, baselines).sort_values(["pos_primary","VORP"], ascending=[True, False])
        c1, c2 = st.columns(2)
        with c1:
            st.markdown(f"### {team}")
            st.dataframe(
                team_proj[["name","pos_primary","ros_points","VORP"]]
                    .rename(columns={"pos_primary":"pos","ros_points":"ROS pts"})
                    .round({"ROS pts":1, "VORP":1}),
                width='stretch', height=420
            )
        with c2:
            agg = (team_proj.groupby("pos_primary")
                   .agg(ros=("ros_points","sum"), vorp=("VORP","sum"), count=("player_id","count"))
                   .reindex(["QB","RB","WR","TE","K","DEF"]))
            st.markdown("### Value by position")
            st.dataframe(agg.round(1), width='stretch')

    with tab2:
        st.subheader("Trade ideas (1-for-1, both teams improve)")
        trades = load_trades()
        if trades.empty:
            st.info("No mutually beneficial 1-for-1 trades at the current threshold. Run `python trade_finder.py` after updating projections.")
        else:
            teams = sorted(set(trades["team_a"]).union(set(trades["team_b"])))
            pick = st.multiselect("Filter by team(s)", teams, default=teams)
            filt = trades[(trades["team_a"].isin(pick)) | (trades["team_b"].isin(pick))].copy()
            min_each = st.slider("Minimum delta for each team (ROS pts)", 0.0, 5.0, 0.5, 0.1)
            filt = filt[(filt["delta_a"] >= min_each) & (filt["delta_b"] >= min_each)]
            st.dataframe(
                filt.sort_values(["delta_sum","delta_a","delta_b"], ascending=False).reset_index(drop=True),
                width='stretch', height=520
            )
            st.caption("Δ = projected change in each team’s optimal starting lineup after the trade.")

if __name__ == "__main__":
    main()
