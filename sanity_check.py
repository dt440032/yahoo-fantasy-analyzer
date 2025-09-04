import sys
from yahoo_oauth import OAuth2
import yahoo_fantasy_api as yfa

def main():
    oauth = OAuth2(None, None, from_file="oauth2.json")
    if not oauth.token_is_valid():
        oauth.refresh_access_token()

    gm = yfa.Game(oauth, 'nfl')
    league_ids = gm.league_ids()
    if not league_ids:
        print("No NFL leagues found for this Yahoo account/season.")
        sys.exit(0)

    print("✅ Connected. Your NFL Yahoo league IDs:")
    for lid in league_ids:
        print(" -", lid)

    first = league_ids[0]
    lg = yfa.League(oauth, first)
    teams = lg.teams()  # list of names (strings)
    print(f"\nTeams in league {first}:")
    for name in teams:
        print(" -", name)

if __name__ == "__main__":
    main()
