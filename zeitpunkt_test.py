"""Wann weiss das Modell etwas, das der Markt erst spaeter einpreist?

Rechnet aus dem Git-Verlauf von data/app_data.json und data/model.json fuer
jeden Lauf seit 1.11.2026 nach, wo Modell und Quote standen (Code von heute,
Daten von damals - kein Blick in die Zukunft). Fuer jedes Zeitfenster vor
Anpfiff: Korrelation zwischen Modellabstand und Bewegung der Quote bis zum
Schluss, dazu die Kontrolle auf ein Messartefakt (zittert die Quote nur kurz,
sehen Abstand und spaetere Bewegung denselben Fehler).

Stand 20.12.2026, Wochen 8-15 ohne Woche 18, rund 90 Spiele je Fenster:
  So/Mo  r=+0,47 t=4,98 | Di/Mi r=+0,38 t=3,79 | Mi/Do r=+0,27 t=2,58
  Abstand -> Bewegung erst ab >=20 h spaeter: r=+0,37 t=3,73 (kein Artefakt)
  Der Markt laeuft nicht zurueck: letzte 24-h-Aenderung -> weitere Bewegung r=-0,04

Aufruf im Repo-Wurzelordner:  python zeitpunkt_test.py
"""
import io, json, subprocess, urllib.request
import numpy as np
import pandas as pd
from update_data import predict_game, GAMES_URL

def git(*a):
    return subprocess.run(["git", *a], capture_output=True, text=True).stdout

def ml2p(m):
    m = m.astype(float)
    with np.errstate(divide="ignore", invalid="ignore"):
        return np.where(m < 0, -m / (-m + 100.0), 100 / (m + 100.0))

G = pd.read_csv(io.StringIO(urllib.request.urlopen(GAMES_URL).read().decode()))
saison = int(G.season.max())
G = G[(G.season == saison) & G.home_score.notna() & (G.week != 18)].copy()
ph, pa = ml2p(G.home_moneyline.values), ml2p(G.away_moneyline.values)
G["p_close"] = ph / (ph + pa)
G["key"] = G.week.astype(str) + "-" + G.away_team + "-" + G.home_team
G["ko"] = pd.to_datetime(G.gameday + " " + G.gametime).dt.tz_localize("America/New_York").dt.tz_convert("UTC")

zeilen = []
for c in git("log", "--reverse", "--format=%H %cI", "--since=2026-10-31", "--", "data/app_data.json").split("\n"):
    if not c.strip():
        continue
    h, ts = c.split()
    try:
        d = json.loads(git("show", f"{h}:data/app_data.json"))
        m = json.loads(git("show", f"{h}:data/model.json"))
    except json.JSONDecodeError:
        continue
    if len(m.get("coef", [])) != 12:
        continue
    for g in d["schedule"]:
        if g.get("hs") is not None or not g.get("mh") or not g.get("ma"):
            continue
        p = predict_game(g, d["teams"], m)
        if p is not None:
            zeilen.append((f"{g['w']}-{g['a']}-{g['h']}", ts, p, (1 / g["mh"]) / (1 / g["mh"] + 1 / g["ma"])))
Z = pd.DataFrame(zeilen, columns=["key", "stamp", "p_mod", "p_mkt"])
Z["stamp"] = pd.to_datetime(Z.stamp, utc=True)
Z = Z.merge(G[["key", "ko", "p_close"]], on="key")
Z = Z[Z.stamp < Z.ko].sort_values(["key", "stamp"])
Z["std"] = (Z.ko - Z.stamp).dt.total_seconds() / 3600

def korr(x, y):
    r = float(np.corrcoef(x, y)[0, 1]); n = len(x)
    return r, r * np.sqrt((n - 2) / (1 - r * r)), n

print(f"{'Fenster':18s} {'r':>6s} {'t':>6s} {'n':>4s}  Abstand>=5: Bewegung zu uns")
for lo, hi, lab in [(144, 200, "6-8 Tage (So/Mo)"), (120, 144, "5-6 Tage (Mo/Di)"), (96, 120, "4-5 Tage (Di/Mi)"),
                    (72, 96, "3-4 Tage (Mi/Do)"), (48, 72, "2-3 Tage (Do/Fr)"), (24, 48, "1-2 Tage (Fr/Sa)"),
                    (2.5, 24, "< 1 Tag")]:
    s = Z[(Z["std"] >= lo) & (Z["std"] < hi)].groupby("key").head(1)
    gap, mov = s.p_mod - s.p_mkt, s.p_close - s.p_mkt
    r, t, n = korr(gap, mov)
    b = s[gap.abs() >= 0.05]
    zu = np.sign(b.p_mod - b.p_mkt) * (b.p_close - b.p_mkt)
    print(f"{lab:18s} {r:+6.3f} {t:+6.2f} {n:4d}  {100 * zu.mean():+5.2f} Pkt, {100 * (zu > 0.005).mean():.0f} % zu uns (n={len(b)})")

# Artefakt-Kontrolle im Fenster Mo-Mi
spaeter = []
for key, s in Z.groupby("key"):
    w = s[(s["std"] >= 96) & (s["std"] < 144)]
    if not len(w):
        continue
    r0 = w.iloc[0]
    nach = s[s.stamp >= r0.stamp + pd.Timedelta(hours=20)]
    vor = s[s.stamp <= r0.stamp - pd.Timedelta(hours=20)]
    spaeter.append((r0.p_mod - r0.p_mkt,
                    (r0.p_close - nach.iloc[0].p_mkt) if len(nach) else np.nan,
                    (r0.p_mkt - vor.iloc[-1].p_mkt) if len(vor) else np.nan,
                    r0.p_close - r0.p_mkt))
A = pd.DataFrame(spaeter, columns=["gap", "mov_spaeter", "d_vor", "mov"])
a = A.dropna(subset=["mov_spaeter"]); r, t, n = korr(a.gap, a.mov_spaeter)
print(f"\nKontrolle Mo-Mi: Abstand -> Bewegung erst ab >=20 h spaeter: r={r:+.3f} t={t:+.2f} n={n}")
a = A.dropna(subset=["d_vor"]); r, t, n = korr(a.d_vor, a.mov)
print(f"Kontrolle Mo-Mi: letzte 24-h-Aenderung der Quote -> weitere Bewegung: r={r:+.3f} t={t:+.2f} n={n}")
