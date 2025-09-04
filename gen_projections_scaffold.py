import csv
from yahoo_oauth import OAuth2
import yahoo_fantasy_api as yfa

oauth = OAuth2(None, None, from_file="oauth2.json")
if not oauth.token_is_valid():
    oauth.refresh_access_token()

gm = yfa.Game(oauth, 'nfl')
league_id = gm.league_ids()[0]
lg = yfa.League(oauth, league_id)

rows = []
for team_key in lg.teams():
    team = yfa.Team(oauth, team_key)
    for p in team.roster():
        rows.append({
            "player_id": p.get("player_id",""),
            "name": p.get("name") or p.get("name_full") or "",
            "pos_primary": (p.get("eligible_positions") or [p.get("position_type","")])[0],
            "team_key": team_key,
            "ros_points": ""  # fill later if you want
        })

rows.sort(key=lambda r: (r["pos_primary"], r["name"]))

with open("projections.csv", "w", newline="") as f:
    w = csv.DictWriter(f, fieldnames=["player_id","name","pos_primary","team_key","ros_points"])
    w.writeheader()
    w.writerows(rows)

print("Wrote projections.csv with all league players. You can fill 'ros_points' later (optional).")
