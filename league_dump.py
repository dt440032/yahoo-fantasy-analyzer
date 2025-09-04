import sys
from yahoo_oauth import OAuth2
import yahoo_fantasy_api as yfa

def get_team_name(oauth, team_key: str) -> str:
    """
    yfa.League(...).teams() returns team keys.
    Use yfa.Team(...).team_info() to get the display name.
    """
    t = yfa.Team(oauth, team_key)
    info = t.team_info()  # dict with metadata, including name
    # Different library versions store this slightly differently; try common spots:
    name = (
        info.get("name")
        or info.get("team_name")
        or info.get("nickname")
        or info.get("name_full")
        or str(team_key)
    )
    return name

def main():
    oauth = OAuth2(None, None, from_file="oauth2.json")
    if not oauth.token_is_valid():
        oauth.refresh_access_token()

    gm = yfa.Game(oauth, 'nfl')
    league_ids = gm.league_ids()
    if not league_ids:
        print("No NFL leagues found for this Yahoo account/season.")
        sys.exit(0)

    league_id = league_ids[0]
    lg = yfa.League(oauth, league_id)

    team_keys = lg.teams()  # list of keys like '461.l.321738.t.1'
    print(f"League {league_id} — {len(team_keys)} teams\n")

    # Map team_key -> display name
    key_to_name = {}
    for k in team_keys:
        try:
            key_to_name[k] = get_team_name(oauth, k)
        except Exception as e:
            key_to_name[k] = k
            print(f"Warning: name lookup failed for {k}: {e}")

    print("Teams:")
    for k in team_keys:
        print(f" - {key_to_name[k]} ({k})")

    print("\n=== Rosters ===")
    for k in team_keys:
        team = yfa.Team(oauth, k)
        roster = team.roster()
        print(f"\n{k} — {key_to_name[k]} ({len(roster)} players)")
        for p in roster:
            name = p.get("name") or p.get("name_full") or p.get("display_name") or "Unknown"
            elig = ",".join(p.get("eligible_positions", [])) if p.get("eligible_positions") else (p.get("position_type") or "")
            print(f"  • {name}  [{elig}]")

if __name__ == "__main__":
    main()
