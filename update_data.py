"""
Gridiron Modell - naechtliches Daten-Update + Modell-Neutraining (V4).
Laeuft per GitHub Action:
1. Laedt nflverse-Daten (Spiele, Team-Stats, Injuries)
2. Berechnet Elo, QB-Ratings, EPA-Features
3. Trainiert das Logit-Modell NEU auf allen abgeschlossenen Spielen
4. Schreibt data/app_data.json, data/model.json, data/elo_history.csv, REPORT.md
"""
import io
import os
import sys
import json
import math
import datetime
import urllib.request
from collections import defaultdict, Counter

import pandas as pd
import numpy as np
from sklearn.linear_model import LogisticRegression
from sklearn.preprocessing import StandardScaler

GAMES_URL = "https://raw.githubusercontent.com/nflverse/nfldata/master/data/games.csv"
STATS_URL = "https://github.com/nflverse/nflverse-data/releases/download/stats_team/stats_team_week_{y}.csv"
INJ_URL = "https://github.com/nflverse/nflverse-data/releases/download/injuries/injuries_{y}.csv"
SNAP_URL = "https://github.com/nflverse/nflverse-data/releases/download/snap_counts/snap_counts_{y}.csv"
PSTAT_URL = "https://github.com/nflverse/nflverse-data/releases/download/stats_player/stats_player_week_{y}.csv"
DEPTH_URL = "https://github.com/nflverse/nflverse-data/releases/download/depth_charts/depth_charts_{y}.csv"

# Positionsgruppen fuer die Aufstellung
OFF_POS = ["QB", "RB", "WR", "TE", "T", "G", "C", "OL", "OT", "OG", "FB"]
DEF_POS = ["DE", "DT", "NT", "EDGE", "DL", "LB", "OLB", "ILB", "MLB", "CB", "S", "SS", "FS", "DB"]
# Wie viele Starter je Gruppe angezeigt werden
LINEUP_SLOTS = {"QB": 1, "RB": 1, "WR": 3, "TE": 1, "OL": 5, "DL": 4, "LB": 3, "DB": 4}


def lookup_qb_rating(qb_rating, name):
    """Karriere-Rating eines QB - direkt oder ueber normalisierten Namen."""
    if name in qb_rating:
        return qb_rating[name]
    target = norm_name(name)
    for k, v in qb_rating.items():
        if norm_name(k) == target:
            return v
    return None


def qb_wert(qb_rating, qb_starts, name):
    """Wert eines Quarterbacks - nach GENAU der Regel, mit der trainiert wurde.

    Im Training bekommt ein QB mit weniger als QB_MIN_STARTS Starts den
    Ersatzwert QB_REPL, egal wie seine ein, zwei Spiele liefen. Die Vorhersage
    muss dieselbe Regel anwenden, sonst sieht das Modell zur Laufzeit Werte,
    die es im Training fuer solche Spieler nie gesehen hat. Bis September 2026
    nahm die Pipeline hier das rohe Rating - behoben mit dem QB-Ranking.

    modell: der Wert, mit dem gerechnet wird
    roh:    das tatsaechliche Rating (None ohne ein einziges bewertetes Spiel)
    """
    roh, starts = None, 0
    if isinstance(name, str) and name:
        roh = lookup_qb_rating(qb_rating, name)
        starts = qb_starts.get(name, 0)
        if not starts:
            ziel = norm_name(name)
            starts = next((v for k, v in qb_starts.items() if norm_name(k) == ziel), 0)
    neu = 1 if (roh is None or starts < QB_MIN_STARTS) else 0
    return {"modell": round(QB_REPL if neu else roh, 4),
            "roh": None if roh is None else round(roh, 4),
            "starts": int(starts), "neu": neu}


def norm_name(n):
    """Vereinheitlicht Schreibweisen: Punkte, Suffixe, Gross-/Kleinschreibung."""
    if not isinstance(n, str):
        return ""
    s = n.lower().replace(".", "").replace("'", "").replace("-", " ")
    for suf in (" jr", " sr", " ii", " iii", " iv", " v"):
        if s.endswith(suf):
            s = s[: -len(suf)]
    return " ".join(s.split())


def lookup_rating(rate, name, team):
    """Rating per (Name, Team), sonst per normalisiertem Namen."""
    v = rate.get((name, team))
    if v is not None:
        return v
    return rate.get(norm_name(name))


def pos_group(p):
    if p in ("T", "G", "C", "OL", "OT", "OG"):
        return "OL"
    if p in ("DE", "DT", "NT", "EDGE", "DL"):
        return "DL"
    if p in ("LB", "OLB", "ILB", "MLB"):
        return "LB"
    if p in ("CB", "S", "SS", "FS", "DB"):
        return "DB"
    if p in ("QB", "RB", "WR", "TE", "FB"):
        return "RB" if p == "FB" else p
    return None

K, HOME_ADV, START, REG = 20, 48, 1500, 0.33
QB_ALPHA = 2 / (12 + 1)
QB_REPL = -0.06
QB_MIN_STARTS = 3
STATS_FROM = 2006
INJ_FROM = 2009
TRAIN_FROM = 2010

FEATURE_ORDER = ["elo_diff", "qb_diff", "off_diff", "def_diff", "cpoe_diff", "rest_diff",
                 "inj_diff", "qb_new_diff", "bye_diff", "tz_shift_away", "west_early_away",
                 "mkt_diff"]

# Aktive Merkmale. Die uebrigen bleiben in FEATURE_ORDER und model.json stehen,
# bekommen aber den Koeffizienten 0 - so rechnen alte und neue Oberflaeche, die
# beide elf Werte in fester Reihenfolge erwarten, ohne Anpassung richtig weiter.
#
# Gemessen im September 2026 am echten Trainingsdatensatz, walk-forward 2016-2025
# (2672 Spiele, jede Saison nur mit den Jahren davor trainiert):
#   - einzeln weggelassen verschlechtern NUR elo_diff, qb_diff und inj_diff
#     die Vorhersage belegbar; west_early_away verbessert sie weggelassen sogar
#   - dieses Kernmodell: LogLoss 0,6245 gegen 0,6252 mit allen elf, Unterschied
#     nicht von null zu unterscheiden; kein systematischer Verlust nach Saison-
#     phase oder Jahrgang; Tipps gegen den Markt gleich oft und gleich schlecht
# Weniger Merkmale heisst hier also: gleich gut, einfacher, jede Prognose erklaerbar.
#
# Seit November 2026 dazu mkt_diff: Teamstaerken aus den Schlussquoten der
# VERGANGENEN Spiele (siehe markt_ratings()). Walk-forward 2016-2025 zusammen
# mit Elo, QB und Verletzungen: LogLoss -0,0033 (95 %: -0,0073 bis +0,0007),
# Treffer 65,1 % statt 64,5 %. Knapp, aber der groesste Gewinn, den eine von
# sieben getesteten Ideen fuer das eigene Modell gebracht hat. Die monatliche
# Selbstpruefung (pruefung.py) misst weiter, ob er bleibt.
AKTIV = ["elo_diff", "qb_diff", "inj_diff", "mkt_diff"]

# Seit 2021 hat die Hauptrunde 18 Wochen; 19-22 sind Wildcard, Divisional,
# Conference Championship und Super Bowl (Nummerierung von nflverse).
LETZTE_SAISONWOCHE = 18

# Markt-Ratings: wie stark der Markt jedes Team in den letzten Monaten
# eingeschaetzt hat, aus den Schlussquoten bereits gespielter Spiele.
MR_HALBWERT_WOCHEN = 8      # aeltere Spiele zaehlen halb so viel je 8 Wochen
MR_FENSTER_TAGE = 400
MR_RIDGE = 2.0              # zieht Teams mit wenig Daten zur Mitte
MR_UMZUG = {"OAK": "LV", "SD": "LAC", "STL": "LA"}

TZ = {"BUF": 0, "MIA": 0, "NE": 0, "NYJ": 0, "NYG": 0, "PHI": 0, "PIT": 0, "BAL": 0,
      "CIN": 0, "CLE": 0, "WAS": 0, "CAR": 0, "ATL": 0, "JAX": 0, "TB": 0, "IND": 0,
      "DET": 0, "CHI": -1, "GB": -1, "MIN": -1, "DAL": -1, "HOU": -1, "TEN": -1,
      "NO": -1, "KC": -1, "DEN": -2, "ARI": -2, "SEA": -3, "SF": -3, "LA": -3,
      "LAC": -3, "LV": -3, "OAK": -3, "SD": -3, "STL": -1}

NAMES = {"ARI": "Cardinals", "ATL": "Falcons", "BAL": "Ravens", "BUF": "Bills",
         "CAR": "Panthers", "CHI": "Bears", "CIN": "Bengals", "CLE": "Browns",
         "DAL": "Cowboys", "DEN": "Broncos", "DET": "Lions", "GB": "Packers",
         "HOU": "Texans", "IND": "Colts", "JAX": "Jaguars", "KC": "Chiefs",
         "LA": "Rams", "LAC": "Chargers", "LV": "Raiders", "MIA": "Dolphins",
         "MIN": "Vikings", "NE": "Patriots", "NO": "Saints", "NYG": "Giants",
         "NYJ": "Jets", "PHI": "Eagles", "PIT": "Steelers", "SEA": "Seahawks",
         "SF": "49ers", "TB": "Buccaneers", "TEN": "Titans", "WAS": "Commanders"}

# Historische Trefferquoten je Spiel-Archetyp (Walk-Forward 2018-2025, Basis 65.5 %)
ARCHETYPES = {
    "Heimfavorit":          {"hit": 69.0, "n": 1055},
    "Gastfavorit":          {"hit": 68.6, "n": 423},
    "Enges Spiel":          {"hit": 58.5, "n": 709},
    "Division":             {"hit": 65.9, "n": 768},
    "QB-Neuling":           {"hit": 70.4, "n": 253},
    "Ruhe-Ungleichgewicht": {"hit": 65.1, "n": 470},
    "Saisonstart":          {"hit": 63.8, "n": 373},
}
# Korrelation der Modellfehler zwischen Archetypen (wochenweise, 2018-2025)
ARCH_CORR = {
    "Heimfavorit":          {"Division": 0.30, "Enges Spiel": 0.00, "Ruhe-Ungleichgewicht": 0.32, "Gastfavorit": 0.05, "Saisonstart": 0.72},
    "Division":             {"Heimfavorit": 0.30, "Enges Spiel": 0.32, "Ruhe-Ungleichgewicht": 0.28, "Gastfavorit": 0.12, "Saisonstart": 0.20},
    "Enges Spiel":          {"Heimfavorit": 0.00, "Division": 0.32, "Ruhe-Ungleichgewicht": 0.19, "Gastfavorit": -0.01, "Saisonstart": 0.70},
    "Ruhe-Ungleichgewicht": {"Heimfavorit": 0.32, "Division": 0.28, "Enges Spiel": 0.19, "Gastfavorit": 0.20, "Saisonstart": 0.30},
    "Gastfavorit":          {"Heimfavorit": 0.05, "Division": 0.12, "Enges Spiel": -0.01, "Ruhe-Ungleichgewicht": 0.20, "Saisonstart": 0.32},
    "Saisonstart":          {"Heimfavorit": 0.72, "Division": 0.20, "Enges Spiel": 0.70, "Ruhe-Ungleichgewicht": 0.30, "Gastfavorit": 0.32},
}
# Trefferquote bei deutlicher Marktabweichung (>=4 Punkte), nach dominanter Edge-Quelle
EDGE_SOURCES = {
    "qb_diff":  {"hit": 66.2, "n": 207, "label": "QB-Rating",    "trust": "hoch"},
    "elo_diff": {"hit": 65.0, "n": 874, "label": "Elo/Form",     "trust": "hoch"},
    "inj_diff": {"hit": 51.6, "n": 161, "label": "Verletzungen", "trust": "niedrig"},
}
# Merkmale ohne gemessene Trefferquote als Hauptgrund - nur fuer die Beschriftung.
# (Nicht in EDGE_SOURCES: die Oberflaeche rechnet dort mit "hit" und wuerde an
# einem leeren Wert scheitern.)
QUELLEN_LABEL = {"mkt_diff": "Markt-Rating"}

DIVISIONS = {
    "AFC_East": ["BUF", "MIA", "NE", "NYJ"], "AFC_North": ["BAL", "CIN", "CLE", "PIT"],
    "AFC_South": ["HOU", "IND", "JAX", "TEN"], "AFC_West": ["DEN", "KC", "LAC", "LV"],
    "NFC_East": ["DAL", "NYG", "PHI", "WAS"], "NFC_North": ["CHI", "DET", "GB", "MIN"],
    "NFC_South": ["ATL", "CAR", "NO", "TB"], "NFC_West": ["ARI", "LA", "SF", "SEA"],
}

POS_W = {"QB": 10.0, "T": 2.0, "OT": 2.0, "G": 1.2, "OG": 1.2, "C": 1.5, "OL": 1.5,
         "WR": 2.5, "TE": 1.5, "RB": 1.8, "FB": 0.5, "DE": 2.0, "DT": 1.5, "NT": 1.2,
         "DL": 1.7, "EDGE": 2.2, "OLB": 1.8, "ILB": 1.5, "LB": 1.6, "MLB": 1.5,
         "CB": 2.2, "S": 1.6, "SS": 1.6, "FS": 1.6, "DB": 1.8, "K": 0.8, "P": 0.4, "LS": 0.2}
STATUS_W = {"Out": 1.0, "Doubtful": 0.8, "Questionable": 0.35}


def ml_to_dec(ml):
    """Amerikanische Moneyline -> Dezimalquote."""
    if pd.isna(ml) or ml == 0:
        return None
    return round(1 + (100 / abs(ml) if ml < 0 else ml / 100), 2)


def fetch_csv(url):
    try:
        with urllib.request.urlopen(url, timeout=60) as r:
            return pd.read_csv(io.BytesIO(r.read()))
    except Exception as e:
        print(f"  (uebersprungen: {url} -> {e})")
        return None


def markt_ratings(games_all):
    """Teamstaerken aus den Schlussquoten vergangener Spiele.

    Fuer jede Spielwoche wird geschaetzt, wie stark der Markt jedes Team in den
    Monaten DAVOR eingeschaetzt hat: logit(Heimsieg laut Quote) = Heimvorteil +
    Staerke Heim - Staerke Gast, gewichtete Ridge-Regression ueber alle Spiele
    der letzten 400 Tage, neuere Spiele staerker. Stichtag ist jeweils der erste
    Spieltag der Woche - die Quoten der Woche selbst fliessen NICHT ein, sonst
    wuerde das Modell die Quote abschreiben, die es vorhersagen soll.

    Rueckgabe: (Merkmal je Spiel {(saison, woche, heim, gast): Differenz},
                aktuelle Staerken {team: rating} zum Stichtag der offenen Woche)
    """
    imp = lambda ml: np.nan if pd.isna(ml) or ml == 0 else (100 / (ml + 100) if ml > 0 else -ml / (-ml + 100))
    g = games_all[games_all["home_moneyline"].notna() & games_all["away_moneyline"].notna()
                  & games_all["gameday"].notna()].copy()
    ih, ia = g["home_moneyline"].map(imp), g["away_moneyline"].map(imp)
    g["p"] = ih / (ih + ia)
    g = g[(g["p"] > 0.01) & (g["p"] < 0.99)]
    g["dt"] = pd.to_datetime(g["gameday"])
    g["lm"] = np.log(g["p"] / (1 - g["p"]))
    g["h"] = g["home_team"].replace(MR_UMZUG)
    g["a"] = g["away_team"].replace(MR_UMZUG)
    teams = sorted(set(g["h"]) | set(g["a"]))
    ix = {t: i for i, t in enumerate(teams)}
    T = len(teams)
    dts = g["dt"].values
    hi, ai = g["h"].map(ix).values, g["a"].map(ix).values
    lm = g["lm"].values

    def fit(stichtag):
        m = (dts < np.datetime64(stichtag)) & (dts >= np.datetime64(stichtag - pd.Timedelta(days=MR_FENSTER_TAGE)))
        if m.sum() < 80:
            return None
        alter = (np.datetime64(stichtag) - dts[m]).astype("timedelta64[D]").astype(float) / 7.0
        w = np.sqrt(0.5 ** (alter / MR_HALBWERT_WOCHEN))
        n = int(m.sum())
        X = np.zeros((n, T + 1))
        X[np.arange(n), hi[m]] = 1.0
        X[np.arange(n), ai[m]] = -1.0
        X[:, T] = 1.0
        A = X * w[:, None]
        R = MR_RIDGE * np.eye(T + 1)
        R[T, T] = 1e-6
        r = np.linalg.solve(A.T @ A + R, A.T @ (lm[m] * w))
        return {t: float(r[ix[t]]) for t in teams}

    merkmal = {}
    wochen = games_all[games_all["season"] >= TRAIN_FROM - 1].dropna(subset=["gameday"])
    for (s, w), d0 in wochen.groupby(["season", "week"])["gameday"].min().items():
        r = fit(pd.Timestamp(d0))
        if r is None:
            continue
        for h, a in wochen.loc[(wochen["season"] == s) & (wochen["week"] == w), ["home_team", "away_team"]].values:
            merkmal[(int(s), int(w), h, a)] = r.get(MR_UMZUG.get(h, h), 0.0) - r.get(MR_UMZUG.get(a, a), 0.0)
    offen = games_all[games_all["home_score"].isna() & games_all["gameday"].notna()]
    stichtag = pd.Timestamp(offen["gameday"].min()) if len(offen) else pd.Timestamp.now().normalize()
    aktuell = fit(stichtag) or {}
    return merkmal, aktuell


def neutral(g):
    """1, wenn das Spiel auf neutralem Platz steigt: Super Bowl und die
    Auslandsspiele (London, Muenchen, Madrid, Sao Paulo ...). Dort gibt es
    keinen Heimvorteil. 2010-2025 gewannen die nominellen Heimteams auf
    neutralem Platz nur 46,1 % von 76 Spielen; Elo mit Heimvorteil sagte 51,5 %,
    ohne Heimvorteil war es klar besser (LogLoss 0,6452 statt 0,6517)."""
    loc = g.get("location") if hasattr(g, "get") else None
    return 1 if isinstance(loc, str) and loc.strip().lower() == "neutral" else 0


def compute_elo(games):
    """Pre-Game-Elo pro Spiel + finale Ratings."""
    elo = defaultdict(lambda: float(START))
    cur = None
    eh, ea = [], []
    for _, g in games.iterrows():
        if g["season"] != cur:
            if cur is not None:
                for t in list(elo):
                    elo[t] += REG * (START - elo[t])
            cur = g["season"]
        h, a = g["home_team"], g["away_team"]
        eh.append(elo[h]); ea.append(elo[a])
        d = elo[h] + (0 if neutral(g) else HOME_ADV) - elo[a]
        p = 1 / (1 + 10 ** (-d / 400))
        hs, as_ = g["home_score"], g["away_score"]
        act = 1.0 if hs > as_ else (0.5 if hs == as_ else 0.0)
        pdf = hs - as_
        mult = math.log(abs(pdf) + 1) * (2.2 / ((d if hs > as_ else -d) * 0.001 + 2.2)) if pdf else 1.0
        s = K * mult * (act - p)
        elo[h] += s; elo[a] -= s
    return eh, ea, elo, cur


def main():
    print("Lade Spiele...")
    games_all = fetch_csv(GAMES_URL)
    games = games_all.dropna(subset=["home_score", "away_score"]).copy()
    games = games.sort_values(["season", "gameday", "game_id"]).reset_index(drop=True)
    current_season = int(games_all["season"].max())
    print(f"  {len(games)} gewertete Spiele, aktuelle Saison: {current_season}")

    eh, ea, elo, last_elo_season = compute_elo(games)
    # Wenn die neue Saison noch kein Spiel hat, steht die Regression noch aus.
    # Ohne sie waeren alle Vorhersagen auf Basis unregressierter Vorjahres-Ratings
    # zu extrem (Favoriten zu stark, Aussenseiter zu schwach).
    if int(last_elo_season) < current_season:
        for t in list(elo):
            elo[t] += REG * (START - elo[t])
        print(f"  Saison-Regression angewandt ({last_elo_season} -> {current_season})")
    games["elo_home"], games["elo_away"] = eh, ea
    games["elo_diff"] = games["elo_home"] + HOME_ADV * (1 - games.apply(neutral, axis=1)) - games["elo_away"]
    mr_spiel, mr_aktuell = markt_ratings(games_all)
    print(f"  Markt-Ratings: {len(mr_spiel)} Spiele, {len(mr_aktuell)} Teams aktuell")

    print("Lade Team-Stats...")
    frames = [df for y in range(STATS_FROM, current_season + 1)
              if (df := fetch_csv(STATS_URL.format(y=y))) is not None]
    stats = pd.concat(frames, ignore_index=True).copy()
    stats["plays"] = stats["attempts"].fillna(0) + stats["carries"].fillna(0) + stats["sacks_suffered"].fillna(0)
    stats["off_epa_pp"] = (stats["passing_epa"].fillna(0) + stats["rushing_epa"].fillna(0)) / stats["plays"].clip(lower=1)
    stats["dropbacks"] = stats["attempts"].fillna(0) + stats["sacks_suffered"].fillna(0)
    stats["pass_epa_pp"] = stats["passing_epa"].fillna(0) / stats["dropbacks"].clip(lower=1)
    opp = stats[["game_id", "team", "off_epa_pp"]].rename(
        columns={"team": "opponent_team", "off_epa_pp": "def_epa_pp"})
    stats = stats.merge(opp, on=["game_id", "opponent_team"], how="left")
    stats = stats.sort_values(["team", "season", "week"]).reset_index(drop=True)
    # f_* = Stand VOR dem jeweiligen Spiel (fuers Training), f_now_* = inkl. letztem Spiel (fuer Export)
    # Gleitender Durchschnitt mit Sonderregel zum Saisonstart: Das erste Spiel einer
    # neuen Saison ist die erste echte Information ueber den neuen Kader und wiegt
    # daher 60 % statt der ueblichen 18 %. Backtest Wochen 1-4: 61,4 % -> 62,8 %.
    def ewma_saisonstart(grp, col):
        prev, cur_season, n_season = None, None, 0
        vor, jetzt = [], []
        for _, r in grp.iterrows():
            if r["season"] != cur_season:
                cur_season, n_season = r["season"], 0
            vor.append(prev)
            v = r[col]
            if pd.isna(v):
                jetzt.append(prev); n_season += 1; continue
            if prev is None:
                prev = v
            else:
                a = 0.60 if n_season == 0 else 2 / 11
                prev = prev + a * (v - prev)
            jetzt.append(prev)
            n_season += 1
        return vor, jetzt

    stats = stats.sort_values(["team", "season", "week"]).reset_index(drop=True)
    for col, new in [("off_epa_pp", "f_off"), ("def_epa_pp", "f_def"), ("passing_cpoe", "f_cpoe")]:
        stats[new] = np.nan
        stats["now_" + new] = np.nan
        for team, grp in stats.groupby("team", sort=False):
            vor, jetzt = ewma_saisonstart(grp, col)
            stats.loc[grp.index, new] = pd.Series(vor, index=grp.index, dtype="float64")
            stats.loc[grp.index, "now_" + new] = pd.Series(jetzt, index=grp.index, dtype="float64")
    latest = stats.groupby("team").tail(1).set_index("team")

    # ---------- QB-Ratings ----------
    # Bewertet wird die Leistung des SPIELERS (Pass + Lauf), nicht die des Teams.
    # Die alte Team-Zuordnung schrieb einem Quarterback die Bilanz aller Passspiele
    # seines Teams zu - inklusive der Snaps seines Vertreters. Laufstarke QBs wurden
    # ausserdem systematisch unterschaetzt. Backtest: 64,11 % -> 64,33 %.
    qperf = {}
    pframes = [df_ for y in range(max(STATS_FROM, current_season - 12), current_season + 1)
               if (df_ := fetch_csv(PSTAT_URL.format(y=y))) is not None]
    if pframes:
        pl = pd.concat(pframes, ignore_index=True)
        pl = pl[pl["position"] == "QB"].copy()
        for c in ["attempts", "sacks_suffered", "passing_epa", "carries", "rushing_epa"]:
            if c not in pl.columns:
                pl[c] = 0
            pl[c] = pl[c].fillna(0)
        pl["vol"] = pl["attempts"] + pl["sacks_suffered"] + pl["carries"]
        pl_alle = pl.copy()          # ungefiltert - fuer die Saisonzahlen im QB-Ranking
        pl = pl[pl["vol"] >= 10]
        pl["qb_epa"] = (pl["passing_epa"] + pl["rushing_epa"]) / pl["vol"].clip(lower=1)
        for _, r in pl.iterrows():
            qperf[(int(r["season"]), int(r["week"]), r["player_display_name"])] = float(r["qb_epa"])
        print(f"  QB-Leistungen aus Spielerstatistik: {len(qperf)} Auftritte")
    qb_rating, qb_starts = {}, defaultdict(int)
    stat_seasons = set(stats["season"].unique())
    qh, qa, qnh, qna = [], [], [], []
    for _, g in games.iterrows():
        for side, arr, narr in [("home", qh, qnh), ("away", qa, qna)]:
            qb = g[f"{side}_qb_name"]
            if not isinstance(qb, str):
                arr.append(np.nan); narr.append(0); continue
            n = qb_starts[qb]
            arr.append(qb_rating.get(qb, QB_REPL) if n >= QB_MIN_STARTS else QB_REPL)
            narr.append(1 if n < QB_MIN_STARTS else 0)
            wk = pd.to_numeric(g["week"], errors="coerce")
            obs = qperf.get((int(g["season"]), int(wk), qb)) if pd.notna(wk) else None
            if obs is not None:
                r = qb_rating.get(qb, obs)
                qb_rating[qb] = r + QB_ALPHA * (obs - r)
                qb_starts[qb] += 1
    games["qb_h"], games["qb_a"] = qh, qa
    games["qb_new_h"], games["qb_new_a"] = qnh, qna

    # ---------- Aktueller Starting-QB ----------
    # WICHTIG: Der Starter kommt aus dem OFFIZIELLEN DEPTH CHART, nicht aus der
    # Vorsaison. Sonst rechnet das Modell mit Quarterbacks, die das Team laengst
    # verlassen haben - der haeufigste Fehler beim Saisonwechsel. Bewertet wird
    # dann die Karriere-Historie genau dieses Spielers.
    last_played = int(games["season"].max())
    starts = defaultdict(Counter)
    for _, g in games[games["season"] == last_played].iterrows():
        if isinstance(g["home_qb_name"], str):
            starts[g["home_team"]][g["home_qb_name"]] += 1
        if isinstance(g["away_qb_name"], str):
            starts[g["away_team"]][g["away_qb_name"]] += 1

    depth_qb, depth_qbs = {}, defaultdict(list)     # Starter / alle QBs nach Rang
    dc_raw = fetch_csv(DEPTH_URL.format(y=current_season))
    if dc_raw is None or not len(dc_raw):
        dc_raw = fetch_csv(DEPTH_URL.format(y=last_played))
    if dc_raw is not None and len(dc_raw):
        dc_raw = dc_raw[dc_raw["dt"] == dc_raw["dt"].max()]
        qbs = dc_raw[dc_raw["pos_abb"] == "QB"].sort_values("pos_rank")
        for _, r in qbs.iterrows():
            nm = r["player_name"].strip() if isinstance(r["player_name"], str) else None
            if nm and nm not in depth_qbs[r["team"]]:
                depth_qbs[r["team"]].append(nm)
        depth_qb = {t: v[0] for t, v in depth_qbs.items() if v}
        print(f"  Starting-QB aus Depth Chart: {len(depth_qb)} Teams")

    team_qb = {}
    for t in sorted(set(games["home_team"]) | set(games["away_team"])):
        name = depth_qb.get(t)
        source = "depth"
        if not name:                                   # Rueckfall auf die Vorsaison
            cnt = starts.get(t)
            if not cnt:
                continue
            name = cnt.most_common(1)[0][0]
            source = "vorsaison"
        w = qb_wert(qb_rating, qb_starts, name)
        team_qb[t] = {"name": name, "rating": w["modell"], "new": w["neu"], "src": source}
    changed = [t for t in team_qb
               if starts.get(t) and team_qb[t]["name"] != starts[t].most_common(1)[0][0]]
    if changed:
        print(f"  QB-Wechsel gegenueber Vorsaison bei {len(changed)} Teams: "
              + ", ".join(f"{t} -> {team_qb[t]['name']}" for t in changed[:6])
              + (" ..." if len(changed) > 6 else ""))

    # ---------- Injuries: Historie fuers Training + aktueller Stand ----------
    print("Lade Injuries...")
    inj_frames = [df for y in range(INJ_FROM, current_season + 1)
                  if (df := fetch_csv(INJ_URL.format(y=y))) is not None]
    inj_hist = pd.concat(inj_frames, ignore_index=True) if inj_frames else pd.DataFrame(
        columns=["season", "week", "team", "position", "report_status"])
    inj_hist = inj_hist[inj_hist["report_status"].isin(STATUS_W)].copy()
    inj_hist["impact"] = inj_hist["position"].map(POS_W).fillna(1.0) * inj_hist["report_status"].map(STATUS_W)
    team_inj_hist = inj_hist.groupby(["season", "week", "team"])["impact"].sum().reset_index(name="inj_impact")

    inj_impact, qb_out = {}, {}
    cur_inj = inj_hist[inj_hist["season"] == current_season]
    if len(cur_inj):
        wk = cur_inj["week"].max()
        cur_inj = cur_inj[cur_inj["week"] == wk]
        inj_impact = cur_inj.groupby("team")["impact"].sum().round(2).to_dict()
        qb_out = ((cur_inj["position"] == "QB") & (cur_inj["report_status"] == "Out")
                  ).groupby(cur_inj["team"]).max().astype(int).to_dict()

    # ---------- QB-Verfuegbarkeit ----------
    # Der Depth Chart fuehrt einen verletzten Starter oft weiter auf Rang 1
    # (Woche 2/2026: Penix, Murray und Darnold "Out", alle drei weiter Rang 1).
    # Im Training steht immer der QB, der TATSAECHLICH gespielt hat - also der
    # Vertreter. Damit die Vorhersage dasselbe sieht, rechnet sie bei "Out" mit
    # dem ersten gesunden QB dahinter. Das gilt nur, wenn der Bericht fuer die
    # anstehende Woche ist: dienstags liegt noch der Bericht der gespielten
    # Woche vor, und ein Out von damals ist keine Auskunft ueber heute.
    # "Doubtful" und "Questionable" werden nur angezeigt - Doubtful-QBs spielen
    # oefter, als der Name vermuten laesst (Tagovailoa, Woche 2/2026).
    offene = pd.to_numeric(games_all.loc[(games_all["season"] == current_season)
                                         & games_all["home_score"].isna(), "week"], errors="coerce")
    offen_woche = int(offene.min()) if len(offene.dropna()) else None
    qb_bericht, bericht_woche = {}, None
    roh_inj = next((f for f in reversed(inj_frames) if len(f) and int(f["season"].max()) == current_season), None) \
        if inj_frames else None
    if roh_inj is not None:
        bericht_woche = int(roh_inj["week"].max())
        q = roh_inj[(roh_inj["week"] == bericht_woche) & (roh_inj["position"] == "QB")
                    & roh_inj["report_status"].isin(STATUS_W)]
        for _, r in q.iterrows():
            verl = r.get("report_primary_injury")
            qb_bericht[(r["team"], norm_name(r["full_name"]))] = {
                "status": r["report_status"],
                "grund": verl if isinstance(verl, str) else ""}
    frisch = bericht_woche is not None and bericht_woche == offen_woche
    qb_lage = {}
    for t, e in team_qb.items():
        stamm = e["name"]
        # Hat der Depth Chart den Verletzten schon entfernt? Dann ist der
        # Stammspieler der, der diese Saison am haeufigsten gestartet hat.
        if starts.get(t):
            meist = starts[t].most_common(1)[0][0]
            if norm_name(meist) != norm_name(stamm) and (t, norm_name(meist)) in qb_bericht:
                stamm = meist
        info = qb_bericht.get((t, norm_name(stamm)))
        if not info:
            if stamm != e["name"]:
                continue
            qb_lage[t] = {"stamm": stamm}
            continue
        # Ersatz: der erste QB dahinter ohne Out/Doubtful; notfalls ein Doubtful
        kandidaten = [n for n in depth_qbs.get(t, []) if norm_name(n) != norm_name(stamm)]
        stat_ = lambda n: qb_bericht.get((t, norm_name(n)), {}).get("status")
        ersatz = next((n for n in kandidaten if stat_(n) not in ("Out", "Doubtful")),
                      next((n for n in kandidaten if stat_(n) == "Doubtful"), None))
        aktiv = frisch and info["status"] == "Out" and ersatz is not None
        qb_lage[t] = {"stamm": stamm, "ersatz": ersatz, "aktiv": aktiv,
                      "verletzt": dict(info, woche=bericht_woche, frisch=frisch)}
        spielt = ersatz if aktiv else stamm
        if spielt != e["name"]:
            w = qb_wert(qb_rating, qb_starts, spielt)
            team_qb[t] = {"name": spielt, "rating": w["modell"], "new": w["neu"], "src": "verletzung"}
    gemeldet = [f"{t} {v['stamm']} ({v['verletzt']['status']})" for t, v in qb_lage.items() if v.get("verletzt")]
    if gemeldet:
        print(f"  QB im Verletzungsbericht Woche {bericht_woche} "
              f"({'gilt' if frisch else 'veraltet, anstehend ist Woche ' + str(offen_woche)}): " + ", ".join(gemeldet))
    for t, v in qb_lage.items():
        if v.get("aktiv"):
            print(f"  -> {t}: es spielt {v['ersatz']} fuer {v['stamm']}")

    # ---------- Trainings-Matrix + naechtliches Neutraining ----------
    print("Trainiere Modell neu...")
    df = games[games["season"] >= TRAIN_FROM].copy()
    df["week_i"] = pd.to_numeric(df["week"], errors="coerce")
    tf = stats[["game_id", "team", "f_off", "f_def", "f_cpoe"]]
    for side in ["home", "away"]:
        r = {c: f"{side}_{c}" for c in ["f_off", "f_def", "f_cpoe"]}
        df = df.merge(tf.rename(columns=r), left_on=["game_id", f"{side}_team"],
                      right_on=["game_id", "team"], how="left").drop(columns="team")
        ir = team_inj_hist.rename(columns={"team": f"{side}_team", "inj_impact": f"{side}_inj"})
        df = df.merge(ir, left_on=["season", "week_i", f"{side}_team"],
                      right_on=["season", "week", f"{side}_team"], how="left", suffixes=("", "_d"))
        df = df.drop(columns=[c for c in df.columns if c.endswith("_d")])
        df[f"{side}_inj"] = df[f"{side}_inj"].fillna(0)
    df["off_diff"] = df["home_f_off"] - df["away_f_off"]
    df["def_diff"] = df["away_f_def"] - df["home_f_def"]
    df["cpoe_diff"] = df["home_f_cpoe"] - df["away_f_cpoe"]
    df["rest_diff"] = df["home_rest"].fillna(7) - df["away_rest"].fillna(7)
    df["inj_diff"] = df["away_inj"] - df["home_inj"]
    df["qb_diff"] = df["qb_h"] - df["qb_a"]
    df["qb_new_diff"] = df["qb_new_a"] - df["qb_new_h"]
    df["bye_diff"] = (df["home_rest"].fillna(7) >= 13).astype(int) - (df["away_rest"].fillna(7) >= 13).astype(int)
    df["tz_shift_away"] = df.apply(lambda r: abs(TZ.get(r["home_team"], 0) - TZ.get(r["away_team"], 0)), axis=1)
    def west_early(r):
        try:
            hour = int(str(r["gametime"])[:2])
        except (ValueError, TypeError):
            return 0
        return 1 if (TZ.get(r["away_team"], 0) - TZ.get(r["home_team"], 0)) <= -2 and hour <= 13 else 0
    df["west_early_away"] = df.apply(west_early, axis=1)
    df["mkt_diff"] = [mr_spiel.get((int(s), int(w), h, a), np.nan)
                      for s, w, h, a in zip(df["season"], df["week_i"], df["home_team"], df["away_team"])]
    df["y"] = (df["home_score"] > df["away_score"]).astype(int)
    df = df[df["home_score"] != df["away_score"]].dropna(subset=FEATURE_ORDER)

    # Fuer die monatliche Selbstpruefung (pruefung.py): dieselbe Trainings-Matrix,
    # die das Modell sieht, als Datei. Nur auf Anforderung, sonst passiert nichts.
    if os.environ.get("DUMP_FRAME"):
        spalten = ["season", "week_i", "home_team", "away_team", "y",
                   "home_moneyline", "away_moneyline"] + FEATURE_ORDER
        df[[c for c in spalten if c in df.columns]].to_csv(os.environ["DUMP_FRAME"], index=False)
        print(f"  Trainings-Matrix geschrieben: {os.environ['DUMP_FRAME']} ({len(df)} Spiele)")

    akt = [FEATURE_ORDER.index(f) for f in AKTIV]

    def voll_koef(lr_):
        """Koeffizienten auf alle elf Merkmale ausbreiten, inaktive mit 0."""
        k = [0.0] * len(FEATURE_ORDER)
        for i, c in zip(akt, lr_.coef_[0].tolist()):
            k[i] = c
        return k

    # Mittelwert und Streuung je Spalte - fuer die aktiven identisch mit einem nur
    # auf ihnen angepassten Scaler, fuer die inaktiven ohne Wirkung (Koeffizient 0).
    sc = StandardScaler().fit(df[FEATURE_ORDER])
    X = sc.transform(df[FEATURE_ORDER])[:, akt]
    lr = LogisticRegression(max_iter=1000).fit(X, df["y"])
    train_acc = (lr.predict(X) == df["y"]).mean()

    # Bootstrap-Ensemble: misst, wie stabil eine Vorhersage gegenueber der Datenauswahl ist
    print("  Bootstrap-Ensemble (20 Modelle) fuer Konfidenz...")
    boot = []
    rng_b = np.random.default_rng(11)
    for _ in range(20):
        s = df.sample(len(df), replace=True, random_state=int(rng_b.integers(1e6)))
        sc_b = StandardScaler().fit(s[FEATURE_ORDER])
        lr_b = LogisticRegression(max_iter=1000).fit(sc_b.transform(s[FEATURE_ORDER])[:, akt], s["y"])
        boot.append({"mean": [round(v, 5) for v in sc_b.mean_.tolist()],
                     "scale": [round(v, 5) for v in sc_b.scale_.tolist()],
                     "coef": [round(v, 5) for v in voll_koef(lr_b)],
                     "intercept": round(float(lr_b.intercept_[0]), 5)})
    model = {"features": FEATURE_ORDER,
             "mean": [round(x, 5) for x in sc.mean_.tolist()],
             "scale": [round(x, 5) for x in sc.scale_.tolist()],
             "coef": [round(x, 5) for x in voll_koef(lr)],
             "intercept": round(float(lr.intercept_[0]), 5),
             "active": AKTIV,
             "home_adv_elo": HOME_ADV, "qb_repl": QB_REPL,
             "trained": datetime.date.today().isoformat(),
             "train_games": int(len(df)), "boot": boot}
    with open("data/model.json", "w") as f:
        json.dump(model, f, separators=(",", ":"))
    print(f"  Modell neu trainiert: {len(df)} Spiele, {len(AKTIV)} aktive Merkmale, In-Sample {100*train_acc:.1f}%")

    # ---------- Spielplan ----------
    sched = []
    s = games_all[games_all["season"] == current_season].sort_values(["week", "gameday", "gametime"])
    for _, r in s.iterrows():
        done = pd.notna(r["home_score"])
        sched.append({
            "w": int(r["week"]), "d": r["gameday"],
            "t": r["gametime"] if pd.notna(r["gametime"]) else "",
            "a": r["away_team"], "h": r["home_team"],
            "hr": int(r["home_rest"]) if pd.notna(r["home_rest"]) else 7,
            "ar": int(r["away_rest"]) if pd.notna(r["away_rest"]) else 7,
            "rd": int((r["home_rest"] if pd.notna(r["home_rest"]) else 7)
                      - (r["away_rest"] if pd.notna(r["away_rest"]) else 7)),
            "dv": int(r["div_game"]) if pd.notna(r["div_game"]) else 0,
            "as": int(r["away_score"]) if done else None,
            "hs": int(r["home_score"]) if done else None,
            "mh": ml_to_dec(r["home_moneyline"]),
            "ma": ml_to_dec(r["away_moneyline"]),
            "n": neutral(r),
        })

    # ---------- Team-Export (EPA inkl. letztem Spiel) ----------
    teams = {}
    for t in sorted(set(games["home_team"]) | set(games["away_team"])):
        if t not in latest.index or t not in NAMES:
            continue
        r = latest.loc[t]
        teams[t] = {
            "elo": round(elo[t], 1),
            "off_epa": round(float(r["now_f_off"]), 4) if pd.notna(r["now_f_off"]) else 0,
            "def_epa": round(float(r["now_f_def"]), 4) if pd.notna(r["now_f_def"]) else 0,
            "cpoe": round(float(r["now_f_cpoe"]), 3) if pd.notna(r["now_f_cpoe"]) else 0,
            "inj": inj_impact.get(t, 0),
            "qb_out": int(qb_out.get(t, 0)),
            "qb": team_qb.get(t, {}).get("rating", QB_REPL),
            "qb_new": team_qb.get(t, {}).get("new", 1),
            "qb_name": team_qb.get(t, {}).get("name", ""),
            "mr": round(mr_aktuell.get(t, 0.0), 4),
        }
        if qb_lage.get(t, {}).get("verletzt"):
            v = qb_lage[t]
            teams[t]["qb_verletzt"] = {"n": v["stamm"], "status": v["verletzt"]["status"],
                                       "grund": v["verletzt"]["grund"], "ersetzt": v["aktiv"],
                                       "woche": v["verletzt"]["woche"], "frisch": v["verletzt"]["frisch"]}

    with open("data/model.json") as f:
        model_now = json.load(f)
    # Analyse je offenem Spiel: Konfidenz, Archetypen, Edge-Attribution
    print("Analysiere kommende Spiele (Konfidenz, Archetypen, Edge)...")
    analysis = {}
    boot_models = model_now.get("boot", [])
    for g in sched:
        if g["hs"] is not None:
            continue
        p = predict_game(g, teams, model_now)
        if p is None:
            continue
        key = f"{g['w']}-{g['a']}-{g['h']}"
        entry = {"tags": game_archetypes(g, teams, model_now)}
        # Konfidenz: Streuung der Bootstrap-Modelle
        if boot_models:
            x = feature_vector(g, teams, model_now)
            ps = []
            for bm in boot_models:
                z = bm["intercept"]
                for i, v in enumerate(x):
                    z += bm["coef"][i] * ((v - bm["mean"][i]) / bm["scale"][i])
                ps.append(1 / (1 + math.exp(-z)))
            sd = float(np.std(ps))
            entry["sd"] = round(100 * sd, 2)
            entry["conf"] = "hoch" if sd < 0.012 else ("mittel" if sd < 0.022 else "niedrig")
        ea = edge_attribution(g, teams, model_now, p)
        if ea:
            entry["edge"] = ea
        # Erwartete Trefferquote nach Archetyp (Minimum der zutreffenden Typen)
        hits = [ARCHETYPES[t]["hit"] for t in entry["tags"] if t in ARCHETYPES]
        if hits:
            entry["arch_hit"] = min(hits)
        analysis[key] = entry

    print("Lade Aufstellungen...")
    lineup_season = current_season if current_season in stat_seasons else last_played
    try:
        lineups, player_rate = build_lineups(lineup_season, team_qb)
        if not lineups and lineup_season > STATS_FROM:
            lineup_season -= 1          # Saison laeuft, Statistiken noch nicht publiziert
            print(f"  Keine Daten fuer {lineup_season + 1} - weiche auf {lineup_season} aus")
            lineups, player_rate = build_lineups(lineup_season, team_qb)
    except Exception as e:
        print(f"  (Aufstellungen uebersprungen: {e})")
        lineups, player_rate = {}, {}
    print(f"  {len(lineups)} Teams mit Aufstellung (Saison {lineup_season})")

    inj_status = {}
    if len(cur_inj):
        for _, r in cur_inj.iterrows():
            if isinstance(r.get("full_name"), str):
                inj_status[(r["full_name"], r["team"])] = str(r["report_status"])[:1]
    try:
        depth = build_depth_charts(current_season, player_rate, inj_status)
        if not depth:
            depth = build_depth_charts(lineup_season, player_rate, inj_status)
    except Exception as e:
        print(f"  (Depth Charts uebersprungen: {e})")
        depth = {}
    print(f"  {len(depth)} Teams mit Depth Chart")

    print("Protokolliere Linien-Bewegungen...")
    try:
        line_moves = track_lines(games_all, current_season)
    except Exception as e:
        print(f"  (uebersprungen: {e})")
        line_moves = {}
    print(f"  {len(line_moves)} Spiele mit Bewegung >= 1.5 Punkte")

    # Eingefrorene Picks fuer die App mitliefern - nur so kann sie vergangene
    # Wochen ehrlich auswerten. Wuerde sie die Vorhersage nachrechnen, kaeme das
    # heutige Modell zum Zug, das die Ergebnisse laengst kennt.
    print("Simuliere Saison (10.000 Durchlaeufe)...")
    proj = simulate_season(sched, teams, model_now)
    duel = vegas_duel(games_all, teams, model_now, current_season)
    # Erst NACH vegas_duel() einlesen: die Funktion schreibt vegas_duel.csv neu.
    # Frueher stand dieser Block davor - die Seite zeigte dann die Picks des
    # vorherigen Laufs, und im Lauf, der einen Pick einfriert, eine aeltere
    # Fassung als die, die in der Bilanz zaehlt.
    frozen_picks = {}
    try:
        import csv as _csv
        with open("data/vegas_duel.csv") as _f:
            for _r in list(_csv.reader(_f))[1:]:
                if len(_r) >= 5 and _r[0]:
                    try:
                        frozen_picks[_r[0]] = {
                            "pick": _r[1], "p": round(float(_r[4]), 4),
                            "vp": _r[2],
                            "pm": round(float(_r[5]), 4) if len(_r) > 5 and _r[5] else None,
                            "src": _r[6] if len(_r) > 6 else "",
                            "st": _r[7] if len(_r) > 7 else ""}
                    except (ValueError, IndexError):
                        continue
    except FileNotFoundError:
        pass

    # Die offiziellen Picks bleiben reine Modell-Picks. Daneben wird zum selben
    # Zeitpunkt festgehalten, was das Modell MIT den KI-Anpassungen getippt haette.
    ki_protokoll(games_all, teams, model_now, current_season)
    ki_stats = ki_bilanz(games_all, current_season)
    if ki_stats:
        duel["ki"] = ki_stats
    kiadj = {}      # die KI wirkt nicht auf die offiziellen Picks - siehe ki_protokoll()
    print(f"  Duell-Stand: {duel['n']} abgerechnete Spiele, {duel['dis_n']} Uneinigkeiten")

    # ---------- QB-Ranking ----------
    # Pro Team Starter und Vertreter mit dem Modellwert, dazu, was ein Ausfall
    # kostet: Siegwahrscheinlichkeit des Teams daheim gegen ein Liga-Durchschnitts-
    # team, einmal mit Starter, einmal mit Vertreter. Form und Stil sind reine
    # Beschreibung - CPOE, Quote und Laufanteil stehen NICHT im Modell.
    qb_board = qb_rangliste(teams, qb_lage, depth_qbs, qb_rating, qb_starts, qperf,
                            pl_alle if pframes else None, model_now, current_season)
    print(f"  QB-Ranking: {len(qb_board)} Teams")

    frueh = frueh_protokoll(games_all, teams, model_now, current_season)
    if frueh.get("n"):
        print(f"  Dienstags-Messung: {frueh['n']} abgerechnet, Bewegung zur Modellseite "
              f"{frueh.get('bewegung', 0):+.2f} Pkt (t = {frueh.get('t')})")
    kib = ki_bewegung(games_all, teams, model_now, current_season)
    schein = wochenschein(games_all, teams, model_now, current_season, analysis, line_moves)
    if schein:
        print(f"  Wochenschein: {len(schein['tipps'])} Tipps fuer Woche {schein['woche']}"
              + (f", Bilanz {schein['bilanz']['schein']['n']} abgerechnet" if schein["bilanz"]["schein"]["n"] else ""))

    out = {"generated": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
           "season": current_season, "last_result": str(games["gameday"].max()),
           "teams": teams, "schedule": sched, "proj": proj, "duel": duel,
           "kiadj": kiadj, "qbs": qb_board, "schein": schein, "frueh": frueh, "ki_bewegung": kib, "picks": frozen_picks, "analysis": analysis, "archetypes": ARCHETYPES,
           "lineups": lineups, "depth": depth, "line_moves": line_moves, "lineup_season": lineup_season,
           "arch_corr": ARCH_CORR, "edge_sources": EDGE_SOURCES}
    if not sanity_checks(out, model_now, sched, teams, proj):
        print("Abbruch: Daten werden NICHT veroeffentlicht.")
        sys.exit(1)

    with open("data/app_data.json", "w") as f:
        json.dump(out, f, separators=(",", ":"), allow_nan=False)
    print(f"OK: data/app_data.json geschrieben ({len(teams)} Teams, {len(sched)} Spiele Saison {current_season})")

    write_history_and_report(line_moves, teams, sched, current_season, model, proj, duel, games_all)



KONFERENZEN = {"AFC": ["AFC_East", "AFC_North", "AFC_South", "AFC_West"],
               "NFC": ["NFC_East", "NFC_North", "NFC_South", "NFC_West"]}


def _p_markt_sched(g):
    """Entvigte Heimchance aus den Dezimalquoten eines Spielplan-Eintrags, sonst None."""
    mh, ma = g.get("mh"), g.get("ma")
    if not mh or not ma or mh <= 1 or ma <= 1:
        return None
    return (1 / mh) / ((1 / mh) + (1 / ma))


def simulate_season(sched, teams, model, n_sims=10000, seed=7):
    """Monte-Carlo ueber Restsaison UND Playoffs.

    Offene Spiele mit Quote laufen mit der Marktchance (die Prognose der Seite),
    Spiele ohne Quote und jedes denkbare Playoff-Duell mit unserem Modell. Der
    Super Bowl ist neutral, alle anderen Playoff-Spiele hat das besser gesetzte
    Team daheim. Nach der Wildcard-Runde wird neu gesetzt: Platz 1 spielt gegen
    das schlechteste verbliebene Team.

    Gleichstand in der Tabelle: direkter Vergleich unter den punktgleichen Teams,
    dann Divisions- bzw. Conference-Bilanz, dann Zufall. Die NFL hat danach noch
    gemeinsame Gegner, Strength of Victory usw. - das fehlt hier bewusst; es
    entscheidet selten und kaum je zwischen Titelkandidaten.

    Sobald nflverse echte Playoff-Spiele fuehrt (Wochen 19-22), gelten deren
    Paarungen und Ergebnisse; die Setzliste wird dann aus der Wildcard-Paarung
    abgeleitet, damit sie zur echten passt.
    """
    codes = sorted(teams.keys())
    idx = {t: i for i, t in enumerate(codes)}
    T = len(codes)
    div_of = np.full(T, -1); conf_of = np.full(T, -1)
    for k, (div, ts) in enumerate(DIVISIONS.items()):
        for t in ts:
            if t in idx:
                div_of[idx[t]] = k
                conf_of[idx[t]] = 0 if div.startswith("AFC") else 1
    gleiche_div = (div_of[:, None] == div_of[None, :]) & (div_of[:, None] >= 0)
    gleiche_conf = (conf_of[:, None] == conf_of[None, :]) & (conf_of[:, None] >= 0)
    np.fill_diagonal(gleiche_div, False); np.fill_diagonal(gleiche_conf, False)

    # ---- Hauptrunde: alles in halben Siegen (x2), damit Unentschieden ganzzahlig bleiben
    base = np.zeros(T); base_div = np.zeros(T); base_conf = np.zeros(T)
    h2h_w = np.zeros((T, T), dtype=np.int16); h2h_g = np.zeros((T, T), dtype=np.int16)
    n_div = np.zeros(T); n_conf = np.zeros(T)
    offen = []
    playoff_spiele = {}
    for g in sched:
        if g["h"] not in idx or g["a"] not in idx:
            continue
        hi, ai = idx[g["h"]], idx[g["a"]]
        if g["w"] > LETZTE_SAISONWOCHE:
            if g["hs"] is not None:
                wert = 1.0 if g["hs"] > g["as"] else 0.0
            else:
                wert = _p_markt_sched(g)
                if wert is None:
                    wert = predict_game(g, teams, model)
            if wert is not None:
                playoff_spiele.setdefault(g["w"], {})[(hi, ai)] = wert
            continue
        h2h_g[hi, ai] += 2; h2h_g[ai, hi] += 2
        if gleiche_div[hi, ai]:
            n_div[hi] += 1; n_div[ai] += 1
        if gleiche_conf[hi, ai]:
            n_conf[hi] += 1; n_conf[ai] += 1
        if g["hs"] is not None:
            ph = 1.0 if g["hs"] > g["as"] else 0.0 if g["hs"] < g["as"] else 0.5
            base[hi] += ph; base[ai] += 1 - ph
            h2h_w[hi, ai] += int(2 * ph); h2h_w[ai, hi] += int(2 * (1 - ph))
            if gleiche_div[hi, ai]:
                base_div[hi] += ph; base_div[ai] += 1 - ph
            if gleiche_conf[hi, ai]:
                base_conf[hi] += ph; base_conf[ai] += 1 - ph
        else:
            p = _p_markt_sched(g)
            if p is None:
                p = predict_game(g, teams, model)
            if p is not None:
                offen.append((hi, ai, p))
    rng = np.random.default_rng(seed)
    n = n_sims
    wins = np.tile(base, (n, 1)); dwins = np.tile(base_div, (n, 1)); cwins = np.tile(base_conf, (n, 1))
    h2h = np.tile(h2h_w, (n, 1, 1))
    rows = np.arange(n)
    if offen:
        draws = rng.random((n, len(offen))) < np.array([o[2] for o in offen])
        for j, (hi, ai, _) in enumerate(offen):
            d = draws[:, j]
            wins[:, hi] += d; wins[:, ai] += ~d
            if gleiche_div[hi, ai]:
                dwins[:, hi] += d; dwins[:, ai] += ~d
            if gleiche_conf[hi, ai]:
                cwins[:, hi] += d; cwins[:, ai] += ~d
            h2h[:, hi, ai] += 2 * d; h2h[:, ai, hi] += 2 * (~d)

    def schluessel(gruppe, quote):
        """Siege, dann direkter Vergleich unter Punktgleichen der Gruppe, dann quote, dann Zufall."""
        gleich = (wins[:, :, None] == wins[:, None, :]) & gruppe[None, :, :]
        num = (h2h * gleich).sum(axis=2); den = (h2h_g[None, :, :] * gleich).sum(axis=2)
        direkt = np.where(den > 0, num / np.maximum(den, 1), 0.5)
        return wins + 0.01 * direkt + 0.0001 * quote + 1e-7 * rng.random(wins.shape)

    k_div = schluessel(gleiche_div, dwins / np.maximum(n_div, 1))
    k_conf = schluessel(gleiche_conf, cwins / np.maximum(n_conf, 1))
    div_win = np.zeros((n, T), dtype=bool)
    for div, ts in DIVISIONS.items():
        cols = [idx[t] for t in ts if t in idx]
        best = np.argmax(k_div[:, cols], axis=1)
        for k, c in enumerate(cols):
            div_win[best == k, c] = True

    # ---- Setzliste je Conference: (n, 7) Teamindizes, Spalte 0 = Platz 1
    setz = {}
    for ci, (cname, divs) in enumerate(KONFERENZEN.items()):
        cols = np.array([idx[t] for d in divs for t in DIVISIONS[d] if t in idx])
        kc = k_conf[:, cols]
        sieger = np.where(div_win[:, cols], kc, -1e9)
        rest = np.where(div_win[:, cols], -1e9, kc)
        top4 = cols[np.argsort(-sieger, axis=1)[:, :4]]
        wc3 = cols[np.argsort(-rest, axis=1)[:, :3]]
        setz[ci] = np.concatenate([top4, wc3], axis=1)
        # echte Wildcard-Paarungen vorhanden? Dann Setzliste daraus ableiten
        echt = [(h, a) for (h, a) in playoff_spiele.get(19, {}) if conf_of[h] == ci]
        if len(echt) == 3:
            heim = sorted([h for h, _ in echt], key=lambda t: -k_conf[0, t])
            gast = {h: a for h, a in echt}
            drin = set(heim) | set(gast.values())
            erster = max((int(c) for c in setz[ci][0] if int(c) not in drin),
                         key=lambda t: k_conf[0, t], default=int(setz[ci][0][0]))
            fest = [erster] + heim + [gast[heim[2]], gast[heim[1]], gast[heim[0]]]
            setz[ci] = np.tile(np.array(fest), (n, 1))

    # ---- Wahrscheinlichkeiten fuer jedes denkbare Duell (Modell)
    P = np.full((T, T), 0.5); N = np.full((T, T), 0.5)
    for i, hi in enumerate(codes):
        for j, aj in enumerate(codes):
            if i == j:
                continue
            p = predict_game({"h": hi, "a": aj, "hr": 7, "ar": 7, "t": "", "n": 0}, teams, model)
            if p is not None:
                P[i, j] = p
            if i < j:
                q = predict_game({"h": hi, "a": aj, "hr": 7, "ar": 7, "t": "", "n": 1}, teams, model)
                if q is not None:
                    N[i, j], N[j, i] = q, 1 - q

    def spiel(woche, h, a, neutral=False):
        p = (N if neutral else P)[h, a].copy()
        for (gh, ga), wert in playoff_spiele.get(woche, {}).items():
            p[(h == gh) & (a == ga)] = wert
            p[(h == ga) & (a == gh)] = 1 - wert
        return rng.random(len(h)) < p

    runde2 = np.zeros((n, T), dtype=bool); cf = np.zeros((n, T), dtype=bool)
    im_sb = np.zeros((n, T), dtype=bool); titel = np.zeros((n, T), dtype=bool)
    playoff = np.zeros((n, T), dtype=bool); bye = np.zeros((n, T), dtype=bool)
    meister = {}
    platz_zahl = np.zeros((T, 8))
    for ci, S in setz.items():
        for k in range(7):
            platz_zahl[:, k + 1] += np.bincount(S[:, k], minlength=T)
        playoff[rows[:, None], S] = True
        bye[rows, S[:, 0]] = True
        nummer = np.tile(np.arange(1, 8), (n, 1))
        # Wildcard: 2-7, 3-6, 4-5
        weiter_t, weiter_n = [S[:, 0]], [nummer[:, 0]]
        for o, u in [(1, 6), (2, 5), (3, 4)]:
            heim_gew = spiel(19, S[:, o], S[:, u])
            weiter_t.append(np.where(heim_gew, S[:, o], S[:, u]))
            weiter_n.append(np.where(heim_gew, o + 1, u + 1))
        Tm = np.stack(weiter_t, axis=1); Nm = np.stack(weiter_n, axis=1)
        o = np.argsort(Nm, axis=1); Tm = np.take_along_axis(Tm, o, 1); Nm = np.take_along_axis(Nm, o, 1)
        # Stehen echte Paarungen einer Runde fest, gelten sie - auch wenn unsere
        # Setzliste (vereinfachte Tiebreaker) einmal anders aussaehe.
        platz = {int(t): k + 1 for k, t in enumerate(S[0])}
        echt = lambda w: [(h, a) for (h, a) in playoff_spiele.get(w, {}) if conf_of[h] == ci]
        voll = lambda t: np.full(n, t)
        e20 = echt(20)
        if len(e20) == 2:
            (h1, a1), (h2, a2) = e20
            Tm = np.tile(np.array([h1, h2, a2, a1]), (n, 1))
            Nm = np.tile(np.array([platz.get(t, 8) for t in (h1, h2, a2, a1)]), (n, 1))
        runde2[rows[:, None], Tm] = True
        # Divisional: bester gegen schlechtesten, die mittleren gegeneinander
        g1 = spiel(20, Tm[:, 0], Tm[:, 3]); g2 = spiel(20, Tm[:, 1], Tm[:, 2])
        f1t = np.where(g1, Tm[:, 0], Tm[:, 3]); f1n = np.where(g1, Nm[:, 0], Nm[:, 3])
        f2t = np.where(g2, Tm[:, 1], Tm[:, 2]); f2n = np.where(g2, Nm[:, 1], Nm[:, 2])
        # Conference-Finale: besser gesetztes Team daheim
        heim = np.where(f1n < f2n, f1t, f2t); gast = np.where(f1n < f2n, f2t, f1t)
        e21 = echt(21)
        if len(e21) == 1:
            heim, gast = voll(e21[0][0]), voll(e21[0][1])
        cf[rows, heim] = True; cf[rows, gast] = True
        gc = spiel(21, heim, gast)
        meister[ci] = np.where(gc, heim, gast)
        im_sb[rows, meister[ci]] = True
    sb = spiel(22, meister[0], meister[1], neutral=True)
    titel[rows, np.where(sb, meister[0], meister[1])] = True

    def pc(x, i):
        return round(100 * float(x[:, i].mean()), 1)
    erg = {}
    for t in codes:
        i = idx[t]
        e = {"w": round(float(wins[:, i].mean()), 1),
             "po": round(100 * float(playoff[:, i].mean())),
             "dv": round(100 * float(div_win[:, i].mean())),
             "bye": pc(bye, i), "r2": pc(runde2, i), "cf": pc(cf, i),
             "sb": pc(im_sb, i), "titel": pc(titel, i),
             "konf": "AFC" if conf_of[i] == 0 else "NFC" if conf_of[i] == 1 else None}
        if platz_zahl[i].sum() > 0:
            k = int(np.argmax(platz_zahl[i]))
            e["platz"], e["platz_p"] = k, round(100 * float(platz_zahl[i, k]) / n, 1)
        erg[t] = e
    return erg


def build_depth_charts(season, rate, inj_status):
    """Offizielle Depth Charts im ESPN-Stil: Position x String-Tiefe, mit
    Verletzungsstatus und Gridiron-Rating je Spieler."""
    dc = fetch_csv(DEPTH_URL.format(y=season))
    if dc is None or not len(dc):
        return {}
    dc = dc[dc["dt"] == dc["dt"].max()].copy()      # aktuellster Stand
    stamp = str(dc["dt"].iat[0])[:10]
    out = {}
    for team, tg in dc.groupby("team"):
        groups = {}
        for grp_name, gg in tg.groupby("pos_grp"):
            rows = []
            for slot, sg in gg.sort_values("pos_slot").groupby("pos_slot", sort=True):
                sg = sg.sort_values("pos_rank")
                players = []
                for _, r in sg.iterrows():
                    nm = r["player_name"]
                    if not isinstance(nm, str) or not nm.strip():
                        continue                      # leere Namen -> kein NaN im JSON
                    e = {"n": nm, "d": int(r["pos_rank"])}
                    rt = lookup_rating(rate, nm, team)
                    if rt:
                        e["r"] = rt
                    st = inj_status.get((nm, team))
                    if st:
                        e["i"] = st
                    players.append(e)
                if players:
                    rows.append({"pos": sg["pos_abb"].iat[0], "players": players[:3]})
            if rows:
                groups[str(grp_name)] = rows
        if groups:
            out[team] = {"stamp": stamp, "groups": groups}
    return out


def build_lineups(season, team_qb=None):
    """Startaufstellungen je Team mit transparentem Gridiron-Rating (0-99).

    Starter = hoechster Snap-Anteil der letzten Spiele. Rating aus EPA-Produktion
    (Offense) bzw. Impact-Plays je Snap (Defense), ligaweit auf 0-99 normiert.
    """
    snaps = fetch_csv(SNAP_URL.format(y=season))
    pstats = fetch_csv(PSTAT_URL.format(y=season))
    if snaps is None or pstats is None or not len(snaps):
        return {}, {}

    # --- Starter je Team ueber die letzten 6 Wochen ---
    last_wk = snaps["week"].max()
    recent = snaps[snaps["week"] > last_wk - 6].copy()
    recent["snap_pct"] = recent[["offense_pct", "defense_pct"]].max(axis=1)
    agg = (recent.groupby(["team", "player", "position"], as_index=False)
           .agg(snap_pct=("snap_pct", "mean"), games=("player", "size")))
    agg = agg[agg["games"] >= 2]
    snaps["snap_pct_all"] = snaps[["offense_pct", "defense_pct"]].max(axis=1)
    season_agg = (snaps.groupby(["team", "player", "position"], as_index=False)
                  .agg(snap_pct=("snap_pct_all", "mean")))
    agg["grp"] = agg["position"].apply(pos_group)
    agg = agg[agg["grp"].notna()]

    # --- Spieler-Rating ---
    p = pstats.copy()
    for c in ["passing_epa", "rushing_epa", "receiving_epa", "def_sacks", "def_qb_hits",
              "def_tackles_for_loss", "def_interceptions", "def_pass_defended",
              "def_fumbles_forced", "def_tackles_solo", "attempts", "carries",
              "targets", "sacks_suffered"]:
        if c not in p.columns:
            p[c] = 0
        p[c] = p[c].fillna(0)
    grp = p.groupby(["player_display_name", "team"], as_index=False).agg(
        pass_epa=("passing_epa", "sum"), rush_epa=("rushing_epa", "sum"),
        rec_epa=("receiving_epa", "sum"), att=("attempts", "sum"),
        car=("carries", "sum"), tgt=("targets", "sum"), wk=("week", "nunique"),
        sacks=("def_sacks", "sum"), qbh=("def_qb_hits", "sum"),
        tfl=("def_tackles_for_loss", "sum"), ints=("def_interceptions", "sum"),
        pd_=("def_pass_defended", "sum"), ff=("def_fumbles_forced", "sum"),
        tkl=("def_tackles_solo", "sum"))
    grp["off_epa"] = grp["pass_epa"] + grp["rush_epa"] + grp["rec_epa"]
    grp["opps"] = grp["att"] + grp["car"] + grp["tgt"]
    # Haupt-Position je Spieler (haeufigste in den Wochenstats)
    posmap = (p.groupby(["player_display_name", "team"])["position"]
              .agg(lambda s: s.mode().iat[0] if len(s.mode()) else None).reset_index())
    grp = grp.merge(posmap, on=["player_display_name", "team"], how="left")
    grp["grp"] = grp["position"].apply(pos_group)

    OFF_GRPS, DEF_GRPS = {"QB", "RB", "WR", "TE"}, {"DL", "LB", "DB"}
    grp["score"] = np.nan
    grp["nobs"] = 0.0
    off_mask = grp["grp"].isin(OFF_GRPS) & (grp["opps"] >= 8)
    grp.loc[off_mask, "score"] = (grp.loc[off_mask, "off_epa"]
                                  / grp.loc[off_mask, "opps"].clip(lower=1))
    grp.loc[off_mask, "nobs"] = grp.loc[off_mask, "opps"]
    def_mask = grp["grp"].isin(DEF_GRPS) & (grp["wk"] >= 2)
    grp.loc[def_mask, "score"] = ((2.0 * grp["sacks"] + 1.0 * grp["qbh"] + 1.5 * grp["tfl"]
                                   + 3.0 * grp["ints"] + 1.2 * grp["pd_"] + 2.0 * grp["ff"]
                                   + 0.25 * grp["tkl"]) / grp["wk"].clip(lower=1))[def_mask]
    grp.loc[def_mask, "nobs"] = grp.loc[def_mask, "wk"] * 8   # Spiele -> vergleichbare Skala

    # Empirisches Bayes-Shrinkage: wenig Einsatzzeit -> Rating naeher am Gruppendurchschnitt.
    # Verhindert, dass ein Backup mit 10 guten Baellen ueber dem Starter landet.
    SHRINK_K = 60.0
    for g_name, sub in grp[grp["score"].notna()].groupby("grp"):
        prior = float(np.average(sub["score"], weights=sub["nobs"].clip(lower=1)))
        w = sub["nobs"] / (sub["nobs"] + SHRINK_K)
        grp.loc[sub.index, "score"] = w * sub["score"] + (1 - w) * prior

    # Normierung INNERHALB der Positionsgruppe -> QB vergleicht sich mit QBs
    rate = {}
    for g_name, sub in grp[grp["score"].notna()].groupby("grp"):
        if len(sub) < 8:
            continue
        # Skala an Spielern mit echter Einsatzzeit eichen - sonst staucht die
        # geschrumpfte Backup-Masse die Spanne und alle Starter landen am Anschlag
        ref = sub[sub["nobs"] >= 40]
        if len(ref) < 8:
            ref = sub
        lo, hi = ref["score"].quantile(0.10), ref["score"].quantile(0.90)
        for _, r in sub.iterrows():
            v = (r["score"] - lo) / (hi - lo) if hi > lo else 0.5
            val = int(round(45 + 53 * min(1, max(0, v))))
            rate[(r["player_display_name"], r["team"])] = val
            # Zusaetzlich nur nach Namen: faengt Spieler ab, die das Team gewechselt haben
            rate[norm_name(r["player_display_name"])] = val

    # --- Aufstellung zusammenstellen ---
    out = {}
    for team, tg in agg.groupby("team"):
        side = {"off": [], "def": []}
        # Stamm-QB aus der Saisonauswertung hat Vorrang vor dem Snap-Anteil
        # (sonst landet der Backup aus Woche 18 in der Aufstellung)
        starter_qb = (team_qb or {}).get(team, {}).get("name")
        for g_, slots in LINEUP_SLOTS.items():
            sel = tg[tg["grp"] == g_].sort_values("snap_pct", ascending=False)
            if g_ == "QB" and starter_qb:
                prio = sel[sel["player"] == starter_qb]
                if not len(prio):
                    # Stamm-QB spielte zuletzt nicht (Ruhe/Verletzung) -> Saisonwerte nutzen
                    prio = season_agg[(season_agg["team"] == team)
                                      & (season_agg["player"] == starter_qb)].copy()
                if len(prio):
                    sel = pd.concat([prio, sel[sel["player"] != starter_qb]])
            sel = sel.head(slots)
            for _, r in sel.iterrows():
                entry = {"n": r["player"], "p": r["position"],
                         "s": int(round(100 * r["snap_pct"]))}
                rt = lookup_rating(rate, r["player"], team)
                if rt:
                    entry["r"] = rt
                side["off" if g_ in ("QB", "RB", "WR", "TE", "OL") else "def"].append(entry)
        out[team] = side
    return out, rate


LOCK_WINDOW_H = 2.5      # Picks werden erst kurz vor Anpfiff festgeschrieben


def kickoff_utc(g):
    """Anstosszeitpunkt in UTC. Die Spielzeiten stehen in US-Ostkuestenzeit."""
    d = str(g["gameday"])[:10]
    t = str(g["gametime"])[:5] if pd.notna(g.get("gametime")) else "13:00"
    try:
        y, m, day = (int(v) for v in d.split("-"))
        hh, mm = (int(v) for v in t.split(":"))
    except (ValueError, AttributeError):
        return None
    # Sommerzeit in den USA: 2. Sonntag im Maerz bis 1. Sonntag im November
    dow = datetime.date(y, m, day).weekday()
    sun_offset = (dow + 1) % 7
    if 3 < m < 11:
        off = 4
    elif m < 3 or m == 12:
        off = 5
    elif m == 3:
        off = 4 if day - sun_offset >= 8 else 5
    else:
        off = 5 if day - sun_offset >= 1 else 4
    return datetime.datetime(y, m, day, hh, mm, tzinfo=datetime.timezone.utc) + datetime.timedelta(hours=off)


def market_prob(g, pick):
    """Entvigte implizite Wahrscheinlichkeit des Picks aus den Moneylines."""
    dh, da = ml_to_dec(g["home_moneyline"]), ml_to_dec(g["away_moneyline"])
    if not dh or not da:
        return None
    ih, ia = 1 / dh, 1 / da
    p_home = ih / (ih + ia)
    return p_home if pick == g["home_team"] else 1 - p_home


def track_lines(games_all, season):
    """Protokolliert Moneylines je Lauf und meldet auffaellige Bewegungen."""
    import csv, os
    path = "data/line_history.csv"
    rows = []
    if os.path.exists(path):
        with open(path) as f:
            rows = [r for r in list(csv.reader(f))[1:] if len(r) >= 4]
    stamp = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="minutes")
    cur = games_all[(games_all["season"] == season) & games_all["home_score"].isna()]
    latest = {}
    for _, g in cur.iterrows():
        if pd.isna(g["home_moneyline"]) or pd.isna(g["away_moneyline"]):
            continue
        key = f"{int(g['week'])}-{g['away_team']}-{g['home_team']}"
        pm = market_prob(g, g["home_team"])
        if pm is None:
            continue
        latest[key] = pm
        prev = [r for r in rows if r[0] == key]
        if prev and abs(float(prev[-1][2]) - pm) < 0.002:
            continue                      # unveraendert -> keine neue Zeile
        rows.append([key, stamp, f"{pm:.4f}", g["home_team"]])
    # Auf die letzten 60 Tage begrenzen
    cutoff = (datetime.date.today() - datetime.timedelta(days=60)).isoformat()
    rows = [r for r in rows if r[1][:10] >= cutoff]
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["key", "stamp", "p_home", "home_team"])
        w.writerows(rows)
    # Bewegungen berechnen
    moves = {}
    for key, pm in latest.items():
        hist = sorted([r for r in rows if r[0] == key], key=lambda r: r[1])
        if len(hist) < 2:
            continue
        opener = float(hist[0][2])
        move = 100 * (pm - opener)
        if abs(move) >= 1.5:
            moves[key] = {"open": round(100 * opener, 1), "now": round(100 * pm, 1),
                          "move": round(move, 1), "since": hist[0][1][:10],
                          "steps": len(hist)}
    return moves


# ------------------------------------------------------------ Dienstags-Messung
#
# Warum: Die offiziellen Picks werden 2,5 h vor Anpfiff eingefroren - wenn der
# Markt am schaerfsten ist. Rekonstruiert aus dem Git-Verlauf zeigte sich in den
# Wochen 1-8 der Saison 2026: Lag unser Modell am Dienstag der Spielwoche mehr
# als 5 Punkte ueber der Quote, bewegte sich der Markt bis zum Anpfiff im Schnitt
# 1,5 Punkte auf das Modell zu (Korrelation +0,25, t = 2,67, 106 Spiele). Das ist
# die einzige Stelle, an der das Modell erkennbar etwas weiss, das der Markt
# erst spaeter einpreist. Eine Saison ist zu wenig - deshalb wird es ab jetzt
# vorab eingefroren und gemessen.
#
# Gemessen wird an der MARKTBEWEGUNG, nicht nur am Ergebnis. Die Bewegung bis
# zum Anpfiff rauscht viel weniger als Sieg oder Niederlage; ein echter Vorsprung
# zeigt sich dort nach etwa hundert Spielen statt nach zweitausend.
FRUEH_MAX_TAGE = 6.0        # fruehestens 6 Tage vor Anpfiff ...
# Die letzte Saisonwoche wird weder gewettet noch mitgemessen - festgelegt am
# 20.12.2026, VOR dieser Woche: Dort schonen Teams ihre Stammspieler, und davon
# weiss das Modell nichts. 2010-2025 lag Elo in der letzten Woche um 0,075
# LogLoss hinter dem Markt, sonst nur um 0,018 (Markt 72 % Treffer, Elo 66 %).
# Eine Abweichung vom Markt ist dort fast immer eine Kader-Nachricht, die das
# Modell nicht kennt - kein Vorsprung.
FRUEH_SPERRWOCHEN = {18}
FRUEH_MIN_STUNDEN = 24.0    # ... und spaetestens 24 Stunden davor
FRUEH_SCHWELLE = 0.05       # Dienstags-Schein: Modell mindestens 5 Punkte ueber der Quote
FRUEH_MIN_QUOTE = 1.30      # kleinere Quoten kommen nicht auf den Schein


def _markt_heim(g):
    """Entvigte Heim-Wahrscheinlichkeit und beide Dezimalquoten - oder Nones."""
    dh, da = ml_to_dec(g["home_moneyline"]), ml_to_dec(g["away_moneyline"])
    if not dh or not da:
        return None, None, None
    return (1 / dh) / ((1 / dh) + (1 / da)), dh, da


def _spiel(g):
    """Eine Zeile aus games.csv als Eingabe fuer predict_game()."""
    return {"h": g["home_team"], "a": g["away_team"],
            "hr": int(g["home_rest"]) if pd.notna(g["home_rest"]) else 7,
            "ar": int(g["away_rest"]) if pd.notna(g["away_rest"]) else 7,
            "t": g["gametime"] if pd.notna(g["gametime"]) else "",
            "n": neutral(g)}


def _t_wert(x):
    x = np.asarray(x, dtype=float)
    if len(x) < 3 or x.std(ddof=1) == 0:
        return None
    return float(x.mean() / (x.std(ddof=1) / np.sqrt(len(x))))


def frueh_protokoll(games_all, teams, model, season, path="data/frueh_protokoll.csv"):
    """Friert Modell und Quote 1-6 Tage vor Anpfiff ein und rechnet spaeter ab.

    Jede Zeile wird genau einmal geschrieben - beim ersten Lauf im Fenster,
    praktisch am Dienstag oder Mittwoch - und danach nie veraendert.
      seite    das Team, das das Modell hoeher sieht als der Markt
      abstand  Modell minus Markt fuer das HEIMteam
      wette    1, wenn der Abstand mindestens 5 Punkte betraegt und die Quote
               der Modellseite mindestens 1,30 - das ist der Dienstags-Schein
    """
    import csv
    KOPF = ["key", "stamp", "stunden", "p_modell", "p_markt", "q_heim", "q_gast",
            "heim", "seite", "abstand", "wette"]
    zeilen = {}
    if os.path.exists(path):
        with open(path) as f:
            for r in list(csv.reader(f))[1:]:
                if len(r) >= len(KOPF):
                    zeilen[r[0]] = r
    now = datetime.datetime.now(datetime.timezone.utc)
    cur = games_all[games_all["season"] == season]
    neu = 0
    for _, g in cur.iterrows():
        if pd.notna(g["home_score"]):
            continue
        key = f"{int(g['week'])}-{g['away_team']}-{g['home_team']}"
        if key in zeilen:
            continue
        ko = kickoff_utc(g)
        if ko is None:
            continue
        std = (ko - now).total_seconds() / 3600
        if not (FRUEH_MIN_STUNDEN <= std <= FRUEH_MAX_TAGE * 24):
            continue
        pm, dh, da = _markt_heim(g)
        p = predict_game(_spiel(g), teams, model)
        if pm is None or p is None:
            continue
        ab = p - pm
        seite = g["home_team"] if ab > 0 else g["away_team"]
        q = dh if seite == g["home_team"] else da
        wette = 1 if (abs(ab) >= FRUEH_SCHWELLE and q >= FRUEH_MIN_QUOTE
                      and int(g["week"]) not in FRUEH_SPERRWOCHEN) else 0
        zeilen[key] = [key, now.isoformat(timespec="minutes"), f"{std:.1f}", f"{p:.4f}", f"{pm:.4f}",
                       f"{dh:.2f}", f"{da:.2f}", g["home_team"], seite, f"{ab:.4f}", str(wette)]
        neu += 1
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(KOPF)
        for k in sorted(zeilen, key=lambda x: (int(x.split("-")[0]), x)):
            w.writerow(zeilen[k])
    if neu:
        print(f"  Dienstags-Messung: {neu} Spiele vorab eingefroren")

    # ---------- Auswertung ----------
    info = {}
    for _, g in cur.iterrows():
        key = f"{int(g['week'])}-{g['away_team']}-{g['home_team']}"
        ko = kickoff_utc(g)
        pm, dh, da = _markt_heim(g)
        info[key] = {"ko": ko, "pm": pm, "dh": dh, "da": da, "a": g["away_team"], "h": g["home_team"],
                     "sieger": (g["home_team"] if g["home_score"] > g["away_score"] else
                                g["away_team"] if g["away_score"] > g["home_score"] else None)
                     if pd.notna(g["home_score"]) else "offen"}
    dev, mov_heim, mov_seite, wetten, offen = [], [], [], [], []
    for key, r in zeilen.items():
        i = info.get(key)
        if not i:
            continue
        if int(key.split("-")[0]) in FRUEH_SPERRWOCHEN:
            continue                    # festgehalten, aber nicht gewertet (siehe oben)
        ab, pm0, seite = float(r[9]), float(r[4]), r[8]
        gestartet = i["ko"] is not None and i["ko"] <= now
        if gestartet and i["pm"] is not None:
            mh = i["pm"] - pm0
            ms = mh if seite == r[7] else -mh
            dev.append(ab); mov_heim.append(mh); mov_seite.append(ms)
        if r[10] == "1":
            q = float(r[5]) if seite == r[7] else float(r[6])
            if i["sieger"] not in ("offen", None):
                wetten.append({"gewinn": (q - 1) if i["sieger"] == seite else -1.0,
                               "bewegung": (ms if gestartet and i["pm"] is not None else None)})
            elif not gestartet:
                p_seite = float(r[3]) if seite == r[7] else 1 - float(r[3])
                pm_seite0 = pm0 if seite == r[7] else 1 - pm0
                pm_jetzt = None if i["pm"] is None else (i["pm"] if seite == r[7] else 1 - i["pm"])
                q_jetzt = None if not i["dh"] else (i["dh"] if seite == r[7] else i["da"])
                offen.append({"key": key, "team": seite, "gegner": i["a"] if seite == i["h"] else i["h"],
                              "heim": seite == i["h"], "ko": i["ko"].isoformat(timespec="minutes"),
                              "quote": q, "quote_jetzt": q_jetzt, "p_modell": round(p_seite, 4),
                              "p_markt": round(pm_seite0, 4),
                              "p_markt_jetzt": None if pm_jetzt is None else round(pm_jetzt, 4),
                              "stamp": r[1]})
    res = {"regeln": {"max_tage": FRUEH_MAX_TAGE, "min_stunden": FRUEH_MIN_STUNDEN,
                      "schwelle": FRUEH_SCHWELLE, "min_quote": FRUEH_MIN_QUOTE,
                      "sperrwochen": sorted(FRUEH_SPERRWOCHEN)},
           "eingefroren": len(zeilen), "n": len(dev), "offen": sorted(offen, key=lambda x: x["ko"])}
    if len(dev) >= 3:
        korr = float(np.corrcoef(dev, mov_heim)[0, 1]) if np.std(dev) > 0 and np.std(mov_heim) > 0 else None
        res.update({"korr": None if korr is None else round(korr, 3),
                    "t": None if korr is None or abs(korr) >= 1 else
                    round(korr * math.sqrt((len(dev) - 2) / (1 - korr ** 2)), 2),
                    "bewegung": round(100 * float(np.mean(mov_seite)), 2),
                    "zu_uns": round(100 * float(np.mean(np.array(mov_seite) > 0.005)), 1),
                    "weg": round(100 * float(np.mean(np.array(mov_seite) < -0.005)), 1)})
    if wetten:
        gw = [w["gewinn"] for w in wetten]
        bw = [w["bewegung"] for w in wetten if w["bewegung"] is not None]
        res["wetten"] = {"n": len(gw), "treffer": int(sum(1 for x in gw if x > 0)),
                         "roi": round(float(np.mean(gw)), 4),
                         "bewegung": round(100 * float(np.mean(bw)), 2) if bw else None,
                         "t_bewegung": None if _t_wert(bw) is None else round(_t_wert(bw), 2)}
    return res


def ki_bewegung(games_all, teams, model, season, path="data/ki_bewegung.csv"):
    """Misst die KI-Recherche an der Marktbewegung statt nur am Ergebnis.

    Fuer jede Anpassung der KI wird im ersten Lauf nach der Recherche
    festgehalten, wo Modell, Modell+KI und Markt in diesem Moment stehen. Zieht
    der Markt bis zum Anpfiff in die Richtung, in die die KI das Modell geschoben
    hat, wusste sie etwas, bevor es eingepreist war. Das laesst sich nach einigen
    Dutzend Anpassungen beurteilen - ueber die Ergebnisse allein erst nach
    Jahren (ki_test.py, Stand Nov. 2026: 17 Spiele, Urteil fruehestens 2027).
    """
    import csv
    try:
        with open("data/ai_context.json") as f:
            ki = json.load(f).get("games", {})
    except (FileNotFoundError, json.JSONDecodeError, AttributeError):
        ki = {}
    KOPF = ["key", "ki_datum", "stamp", "ha", "aa", "p_modell", "p_ki", "p_markt"]
    zeilen = {}
    if os.path.exists(path):
        with open(path) as f:
            for r in list(csv.reader(f))[1:]:
                if len(r) >= len(KOPF):
                    zeilen[(r[0], r[1])] = r
    now = datetime.datetime.now(datetime.timezone.utc)
    cur = games_all[games_all["season"] == season]
    spiele = {f"{int(g['week'])}-{g['away_team']}-{g['home_team']}": g for _, g in cur.iterrows()}
    neu = 0
    for key, adj in ki.items():
        ha, aa = int(adj.get("ha", 0) or 0), int(adj.get("aa", 0) or 0)
        if not (ha or aa) or key not in spiele:
            continue
        k = (key, str(adj.get("date", "")))
        if k in zeilen:
            continue
        g = spiele[key]
        ko = kickoff_utc(g)
        if pd.notna(g["home_score"]) or ko is None or ko <= now:
            continue
        pm, _, _ = _markt_heim(g)
        p0 = predict_game(_spiel(g), teams, model)
        p1 = predict_game(_spiel(g), teams, model, ha, aa)
        if pm is None or p0 is None or p1 is None:
            continue
        zeilen[k] = [key, k[1], now.isoformat(timespec="minutes"), str(ha), str(aa),
                     f"{p0:.4f}", f"{p1:.4f}", f"{pm:.4f}"]
        neu += 1
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(KOPF)
        for k in sorted(zeilen):
            w.writerow(zeilen[k])
    if neu:
        print(f"  KI-Bewegung: {neu} Anpassungen mit Marktstand festgehalten")
    richt = []
    for (key, _), r in zeilen.items():
        g = spiele.get(key)
        if g is None:
            continue
        ko = kickoff_utc(g)
        pm, _, _ = _markt_heim(g)
        if ko is None or ko > now or pm is None:
            continue
        shift = float(r[6]) - float(r[5])
        if shift == 0:
            continue
        richt.append(np.sign(shift) * (pm - float(r[7])))
    res = {"n": len(richt), "gesamt": len(zeilen)}
    if richt:
        res.update({"bewegung": round(100 * float(np.mean(richt)), 2),
                    "mit_ki": round(100 * float(np.mean(np.array(richt) > 0.005)), 1),
                    "gegen_ki": round(100 * float(np.mean(np.array(richt) < -0.005)), 1),
                    "t": None if _t_wert(richt) is None else round(_t_wert(richt), 2)})
    return res


# ---------------------------------------------------------------- Wochenschein
#
# Der Schein ist eine RECHNUNG, keine Empfehlung. Was er tut und was bewusst
# nicht, steht hier, damit es spaeter niemand aus dem Code herauslesen muss:
#
#  * Gesetzt wird nur, wo das Modell mit dem Markt EINIG ist. Gegen den Markt
#    lag das Modell walk-forward 2016-2025 nur in 42,7 % richtig (372 Spiele) -
#    solche Tipps gehoeren nicht auf einen Schein, so verlockend die Quote ist.
#  * Einzelwetten statt Kombi. Bei einer Kombi multipliziert sich die Marge des
#    Buchmachers mit jedem Tipp; vier Einzelwetten haben denselben Einsatz und
#    eine sehr viel kleinere Streuung.
#  * Einsatz nach Viertel-Kelly, gedeckelt bei 2 % der Rechengroesse. Volles
#    Kelly ist auf geschaetzten Wahrscheinlichkeiten regelmaessig ruinoes.
#  * Zu jedem Tipp steht BEIDES: der Erwartungswert nach dem Modell und der
#    nach der Marktquote. Der zweite ist fast immer negativ - das ist die Marge
#    des Buchmachers. Die Tipps mit dem groessten Modell-EV sind genau die, bei
#    denen das Modell am weitesten vom Markt abweicht; gemessen ist der Markt
#    bisher besser. Wer nur auf die grosse Zahl schaut, liest den Schein falsch.
#  * Der Schein wird je Tipp eingefroren, sobald das Spiel in Reichweite ist -
#    genau wie die Picks. Abgerechnet wird gegen einen stumpfen Vergleich:
#    jeder Favorit des Marktes dieser Woche mit gleichem Einsatz. Erst dieser
#    Vergleich zeigt, ob die Auswahl etwas kann. Auswertung: schein_test.py.
#
# Der erwartete Wert steht und faellt damit, dass die Modellwahrscheinlichkeit
# naeher an der Wahrheit liegt als die Quote. Genau das ist bisher NICHT belegt.
BANK = 100.0             # Rechengroesse fuer die Einsaetze, kein echtes Geld
KELLY_ANTEIL = 0.25      # Viertel-Kelly
MAX_EINSATZ = 0.02       # hoechstens 2 % der Rechengroesse je Tipp
SCHEIN_MAX = 4           # mehr als vier Tipps je Woche sind keine Auswahl mehr
MIN_EV = 0.02            # unter 2 % Erwartungswert lohnt der Aufwand nicht


def schein_gruende(key, g, pick, p, quote, teams, analysis, line_moves, ki):
    """Warum dieser Tipp - in Saetzen, die man ohne Modell versteht."""
    gr = []
    an = (analysis or {}).get(key) or {}
    if p >= 0.7:
        gr.append(f"Klarer Favorit: {pct_de(p)} Siegwahrscheinlichkeit.")
    elif p >= 0.58:
        gr.append(f"Solider Favorit: {pct_de(p)}.")
    else:
        gr.append(f"Enges Spiel, die Quote ({quote:.2f}) zahlt es trotzdem.")
    if an.get("conf"):
        gr.append(f"Vertrauen des Modells: {an['conf']} (Streuung ±{an.get('sd', '?')}).")
    t_pick = (teams or {}).get(pick) or {}
    t_geg = (teams or {}).get(g["home_team"] if pick == g["away_team"] else g["away_team"]) or {}
    v = t_geg.get("qb_verletzt")
    if v and v.get("ersetzt"):
        gr.append(f"Beim Gegner fehlt {v['n']} – das Modell rechnet bereits mit dem Vertreter.")
    v2 = t_pick.get("qb_verletzt")
    if v2:
        gr.append(("Achtung: " if not v2.get("ersetzt") else "") +
                  f"Beim getippten Team steht {v2['n']} im Verletzungsbericht ({v2['status']}).")
    lm = (line_moves or {}).get(key)
    # "move" ist die Veraenderung der Markt-Siegwahrscheinlichkeit des HEIMteams
    # in Prozentpunkten seit Eroeffnung der Quote.
    if lm and abs(lm.get("move", 0) or 0) >= 1.5:
        fuer_uns = (lm["move"] > 0) == (pick == g["home_team"])
        gr.append(f"Der Markt hat sich seit Eröffnung um {abs(lm['move']):.1f} Punkte "
                  + ("auf unsere Seite" if fuer_uns else "auf die Gegenseite") + " bewegt.")
    kg = (ki or {}).get(key) or {}
    if kg.get("summary"):
        gr.append(f"KI-Recherche: {kg['summary']}")
    return gr[:4]


def pct_de(p):
    return f"{p * 100:.0f} %"


def wochenschein(games_all, teams, model, season, analysis, line_moves,
                 path="data/schein_protokoll.csv"):
    """Baut den Wochenschein, friert ihn tippweise ein und rechnet ihn ab."""
    import csv, os
    try:
        with open("data/ai_context.json") as f:
            ki = json.load(f).get("games", {})
    except (FileNotFoundError, json.JSONDecodeError, AttributeError):
        ki = {}

    cur = games_all[games_all["season"] == season].copy()
    offen = cur[cur["home_score"].isna()]
    if not len(offen):
        return None
    woche = int(pd.to_numeric(offen["week"], errors="coerce").min())
    # NUR ungespielte Spiele. Ohne diese Zeile landen Spiele der laufenden
    # Woche, die schon gelaufen sind, im Schein - mit einer Wahrscheinlichkeit,
    # die aus einem Elo von NACH dem Spiel stammt. Genau das ist am 28.09.2026
    # passiert und hat vier wertlose Zeilen ins Protokoll geschrieben.
    spiele = cur[(pd.to_numeric(cur["week"], errors="coerce") == woche) & cur["home_score"].isna()]
    now = datetime.datetime.now(datetime.timezone.utc)

    # ---------- eingefrorene Zeilen laden ----------
    KOPF = ["woche", "key", "art", "pick", "p", "quote", "ev", "einsatz", "locked", "p_markt", "status"]
    zeilen = {}
    if os.path.exists(path):
        with open(path) as f:
            for r in list(csv.reader(f))[1:]:
                if len(r) >= len(KOPF) - 1:
                    zeilen[(r[0], r[1], r[2])] = r

    kandidaten, vergleich = [], []
    for _, g in spiele.iterrows():
        key = f"{woche}-{g['away_team']}-{g['home_team']}"
        gg = _spiel(g)
        p_home = predict_game(gg, teams, model)
        dh, da = ml_to_dec(g["home_moneyline"]), ml_to_dec(g["away_moneyline"])
        if p_home is None or not dh or not da:
            continue
        p_mkt_home = market_prob(g, g["home_team"])
        pick = g["home_team"] if p_home >= 0.5 else g["away_team"]
        mkt_pick = None if p_mkt_home is None else (g["home_team"] if p_mkt_home >= 0.5 else g["away_team"])
        p = p_home if pick == g["home_team"] else 1 - p_home
        quote = dh if pick == g["home_team"] else da
        ev = p * quote - 1
        p_m = None if p_mkt_home is None else (p_mkt_home if pick == g["home_team"] else 1 - p_mkt_home)
        ev_markt = None if p_m is None else p_m * quote - 1
        # Vergleichsschein: stumpf jeder Favorit des Marktes, gleicher Einsatz
        if mkt_pick:
            vergleich.append({"key": key, "pick": mkt_pick,
                              "quote": dh if mkt_pick == g["home_team"] else da,
                              "einsatz": 1.0})
        if mkt_pick and pick != mkt_pick:
            continue                               # gegen den Markt: gemessen ein Verlustgeschaeft
        if ev < MIN_EV or quote <= 1.01:
            continue
        f_kelly = (p * quote - 1) / (quote - 1)
        einsatz = round(min(KELLY_ANTEIL * f_kelly, MAX_EINSATZ) * BANK * 2) / 2
        if einsatz < 0.5:
            continue
        ko = kickoff_utc(g)
        kandidaten.append({
            "key": key, "pick": pick, "gegner": g["home_team"] if pick == g["away_team"] else g["away_team"],
            "heim": pick == g["home_team"], "p": round(p, 4), "quote": quote,
            "ev": round(ev, 4), "ev_markt": None if ev_markt is None else round(ev_markt, 4),
            "p_markt": None if p_m is None else round(p_m, 4), "einsatz": einsatz,
            "ko": ko.isoformat(timespec="minutes") if ko else "",
            "fix": ko is not None and (ko - now).total_seconds() <= LOCK_WINDOW_H * 3600,
            "gruende": schein_gruende(key, g, pick, p, quote, teams, analysis, line_moves, ki),
        })

    kandidaten.sort(key=lambda x: -x["ev"])
    tipps = kandidaten[:SCHEIN_MAX]

    # ---------- festhalten und einfrieren ----------
    # Frueher wurde eine Zeile NUR geschrieben, wenn ein Pipelinelauf zufaellig in
    # die 2,5-Stunden-Sperrfrist vor Anpfiff fiel. Fuer die Abendspiele am
    # Donnerstag, Sonntag und Montag (Anpfiff 00:15-00:20 UTC) laeuft aber kein
    # einziger Cron in diesem Fenster - in den Wochen 4 bis 7 fehlten deshalb
    # ALLE zwoelf Abendspiele im Protokoll. Gemessen wurde also nur der Nachmittag.
    #
    # Jetzt gilt dieselbe Regel wie bei den Picks: Die Zeile wird bei jedem Lauf
    # neu geschrieben, solange das Spiel noch nicht angepfiffen ist, und ist ab
    # dem ersten Lauf innerhalb der Sperrfrist endgueltig. So hat jede Wette eine
    # Aufzeichnung von VOR dem Anpfiff, egal wann die Laeufe fallen.
    jetzt = now.isoformat(timespec="minutes")
    neu_fix = 0
    gelaufen = set(cur.loc[cur["home_score"].notna()].apply(
        lambda r: f"{int(r['week'])}-{r['away_team']}-{r['home_team']}", axis=1)) if len(cur) else set()
    kos = {f"{woche}-{r['away_team']}-{r['home_team']}": kickoff_utc(r) for _, r in spiele.iterrows()}

    def festhalten(k, werte, ko):
        """Schreibt oder aktualisiert eine Zeile. Liefert True, wenn neu eingefroren."""
        alt_ = zeilen.get(k)
        # Altzeilen ohne Status stammen aus der Zeit, als NUR in der Sperrfrist
        # geschrieben wurde - sie sind damit ebenfalls endgueltig.
        if alt_ and (len(alt_) <= 10 or alt_[10] == "fix"):
            return False                                   # endgueltig, nie wieder anfassen
        if k[1] in gelaufen or ko is None or ko <= now:
            return False                                   # nach Anpfiff wird nichts mehr erfasst
        fix = (ko - now).total_seconds() <= LOCK_WINDOW_H * 3600
        zeilen[k] = werte[:8] + [jetzt, werte[8], "fix" if fix else "offen"]
        return fix

    aktuelle_schein = {(str(woche), t["key"], "schein") for t in tipps}
    for t in tipps:
        k = (str(woche), t["key"], "schein")
        werte = [str(woche), t["key"], "schein", t["pick"], f"{t['p']:.4f}", f"{t['quote']:.2f}",
                 f"{t['ev']:.4f}", f"{t['einsatz']:.2f}",
                 f"{t['p_markt']:.4f}" if t["p_markt"] is not None else ""]
        neu_fix += festhalten(k, werte, kos.get(t["key"]))
    for v in vergleich:
        k = (str(woche), v["key"], "vergleich")
        werte = [str(woche), v["key"], "vergleich", v["pick"], "", f"{v['quote']:.2f}", "",
                 f"{v['einsatz']:.2f}", ""]
        neu_fix += festhalten(k, werte, kos.get(v["key"]))

    # Noch nicht endgueltige Schein-Zeilen dieser Woche, die aus der Auswahl
    # gefallen sind, verschwinden wieder - der Schein soll zeigen, was gilt.
    for k in [k for k in list(zeilen)
              if k[0] == str(woche) and k[2] == "schein" and k not in aktuelle_schein
              and not (len(zeilen[k]) > 10 and zeilen[k][10] == "fix")]:
        del zeilen[k]

    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(KOPF)
        for k in sorted(zeilen, key=lambda x: (int(x[0]), x[2], x[1])):
            r = zeilen[k]
            w.writerow(r + [""] * (len(KOPF) - len(r)))
    if neu_fix:
        print(f"  Schein: {neu_fix} Zeilen endgueltig eingefroren (Woche {woche})")

    # ---------- Bilanz ueber alle abgerechneten Zeilen ----------
    erg = {}
    for _, g in cur[cur["home_score"].notna()].iterrows():
        k = f"{int(g['week'])}-{g['away_team']}-{g['home_team']}"
        erg[k] = (g["home_team"] if g["home_score"] > g["away_score"]
                  else g["away_team"] if g["away_score"] > g["home_score"] else None)
    bilanz = {}
    for art in ("schein", "vergleich"):
        eins = gew = n = tr = 0.0
        for (w_, key, a), r in zeilen.items():
            if a != art or key not in erg or erg[key] is None:
                continue
            e = float(r[7]); q = float(r[5])
            eins += e; n += 1
            if r[3] == erg[key]:
                gew += e * q; tr += 1
        bilanz[art] = {"n": int(n), "treffer": int(tr), "einsatz": round(eins, 2),
                       "zurueck": round(gew, 2),
                       "roi": round((gew - eins) / eins, 4) if eins else None}

    ev_summe = round(sum(t["ev"] * t["einsatz"] for t in tipps), 2)
    ev_markt_summe = round(sum((t["ev_markt"] or 0) * t["einsatz"] for t in tipps), 2)
    return {"woche": woche, "stand": jetzt, "tipps": tipps,
            "ev_summe": ev_summe, "ev_markt_summe": ev_markt_summe,
            "einsatz_summe": round(sum(t["einsatz"] for t in tipps), 2),
            "regeln": {"bank": BANK, "kelly": KELLY_ANTEIL, "max": MAX_EINSATZ,
                       "min_ev": MIN_EV, "max_tipps": SCHEIN_MAX},
            "bilanz": bilanz, "vergleich_n": len(vergleich)}


def vegas_duel(games_all, teams, model, season):
    """Friert Modell- und Vegas-Picks vor dem Spiel ein und rechnet spaeter ehrlich ab."""
    import csv, os
    path = "data/vegas_duel.csv"
    rows = {}
    if os.path.exists(path):
        with open(path) as f:
            for r in list(csv.reader(f))[1:]:
                if len(r) >= 4:
                    rows[r[0]] = r
    cur = games_all[games_all["season"] == season]
    for _, g in cur.iterrows():
        key = f"{int(g['week'])}-{g['away_team']}-{g['home_team']}"
        played = pd.notna(g["home_score"])
        existing = rows.get(key)
        ko = kickoff_utc(g)
        now = datetime.datetime.now(datetime.timezone.utc)
        # Ein Pick bleibt aktualisierbar, bis das Spiel in Reichweite ist. Erst dann
        # wird er festgeschrieben. So testet die Bilanz immer das AKTUELLE Modell -
        # und bleibt trotzdem vollstaendig vorab eingefroren.
        frozen = bool(existing) and len(existing) > 7 and existing[7] == "fix"
        in_window = ko is not None and (ko - now).total_seconds() <= LOCK_WINDOW_H * 3600
        if existing is not None and not frozen and not played and not in_window:
            existing = None                      # neu berechnen statt alten Wert behalten
        if existing is None:
            if played or pd.isna(g["spread_line"]) or g["spread_line"] == 0:
                # Ohne Quoten kein Pick. Ein evtl. vorhandener alter Eintrag stammt
                # aus einem frueheren Modellstand und wird verworfen, damit die
                # Bilanz nie auf veralteten Vorhersagen beruht.
                if key in rows and not played:
                    del rows[key]
                continue
            gg = _spiel(g)
            p = predict_game(gg, teams, model)
            if p is None:
                continue
            model_pick = g["home_team"] if p >= 0.5 else g["away_team"]
            vegas_pick = g["home_team"] if g["spread_line"] > 0 else g["away_team"]
            pm = market_prob(g, model_pick)
            gg2 = dict(gg); gg2["mh"] = ml_to_dec(g["home_moneyline"]); gg2["ma"] = ml_to_dec(g["away_moneyline"])
            ea = edge_attribution(gg2, teams, model, p)
            rows[key] = [key, model_pick, vegas_pick,
                         datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="minutes"),
                         f"{max(p, 1 - p):.4f}", f"{pm:.4f}" if pm is not None else "",
                         ea["src"] if ea else "",
                         "fix" if in_window else "offen"]
            continue
        # Bestehender Lock: fehlende Spalten nachtragen, solange das Spiel noch nicht lief
        r = list(existing) + [""] * max(0, 8 - len(existing))
        if in_window and not played and r[7] != "fix":
            r[7] = "fix"                          # ab jetzt unveraenderlich
        if not played:
            if not r[4]:
                gg = _spiel(g)
                p = predict_game(gg, teams, model)
                if p is not None:
                    r[4] = f"{max(p, 1 - p):.4f}"
            if not r[5]:
                pm = market_prob(g, r[1])
                if pm is not None:
                    r[5] = f"{pm:.4f}"
        rows[key] = r[:8]

    fix_n = sum(1 for r in rows.values() if len(r) > 7 and r[7] == "fix")
    offen_n = sum(1 for r in rows.values() if len(r) > 7 and r[7] == "offen")
    print(f"  Picks: {fix_n} festgeschrieben, {offen_n} noch aktualisierbar")
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["key", "model_pick", "vegas_pick", "locked", "p_model", "p_mkt_lock", "edge_src", "status"])
        w.writerows(rows.values())
    # Abrechnung
    stats = {"m": 0, "v": 0, "n": 0, "dis_n": 0, "dis_m": 0}
    # Kalibrierung: vorhergesagte vs. eingetretene Trefferquote pro Confidence-Bucket
    buckets = {"50-58": [0.50, 0.58], "58-70": [0.58, 0.70], "70+": [0.70, 1.01]}
    cal = {b: {"n": 0, "hit": 0, "p_sum": 0.0} for b in buckets}
    clv = {"n": 0, "sum": 0.0, "pos": 0}
    by_src = {}
    for _, g in cur.iterrows():
        if pd.isna(g["home_score"]) or g["home_score"] == g["away_score"]:
            continue
        key = f"{int(g['week'])}-{g['away_team']}-{g['home_team']}"
        if key not in rows:
            continue
        winner = g["home_team"] if g["home_score"] > g["away_score"] else g["away_team"]
        r = rows[key]
        mp, vp = r[1], r[2]
        stats["n"] += 1
        if mp == winner: stats["m"] += 1
        if vp == winner: stats["v"] += 1
        if mp != vp:
            stats["dis_n"] += 1
            if mp == winner: stats["dis_m"] += 1
        if len(r) >= 7 and r[6]:
            s = by_src.setdefault(r[6], {"n": 0, "hit": 0})
            s["n"] += 1
            if mp == winner:
                s["hit"] += 1
        if len(r) >= 5:
            try:
                pm = float(r[4])
                for b, (lo, hi) in buckets.items():
                    if lo <= pm < hi:
                        cal[b]["n"] += 1
                        cal[b]["p_sum"] += pm
                        if mp == winner:
                            cal[b]["hit"] += 1
            except ValueError:
                pass
        # CLV: Markt-Prob des Picks bei Lock vs. Schlusslinie (Lines nach Spielende = Closing)
        if len(r) >= 6 and r[5]:
            p_close = market_prob(g, mp)
            if p_close is not None:
                try:
                    diff = p_close - float(r[5])
                    clv["n"] += 1
                    clv["sum"] += diff
                    if diff > 0.001:
                        clv["pos"] += 1
                except ValueError:
                    pass
    stats["by_src"] = {k: {"n": v["n"], "hit": round(100 * v["hit"] / v["n"])} for k, v in by_src.items() if v["n"] > 0}
    stats["clv"] = {"n": clv["n"],
                    "avg": round(100 * clv["sum"] / clv["n"], 2) if clv["n"] else 0,
                    "pos": round(100 * clv["pos"] / clv["n"]) if clv["n"] else 0}
    stats["cal"] = {b: {"n": c["n"],
                        "pred": round(100 * c["p_sum"] / c["n"], 1) if c["n"] else 0,
                        "real": round(100 * c["hit"] / c["n"], 1) if c["n"] else 0}
                    for b, c in cal.items()}
    return stats


def feature_vector(g, teams, model, adj_home=0, adj_away=0):
    """Feature-Vektor in der Reihenfolge von model["features"] - oder None."""
    h, a = teams.get(g["h"]), teams.get(g["a"])
    if not h or not a:
        return None
    hr, ar = g.get("hr", 7), g.get("ar", 7)
    hour = 99
    try:
        hour = int(str(g.get("t", ""))[:2])
    except (ValueError, TypeError):
        pass
    return [
        (h["elo"] + adj_home) + model["home_adv_elo"] - (a["elo"] + adj_away),
        h.get("qb", 0) - a.get("qb", 0),
        h["off_epa"] - a["off_epa"],
        a["def_epa"] - h["def_epa"],
        h["cpoe"] - a["cpoe"],
        hr - ar,
        a.get("inj", 0) - h.get("inj", 0),
        a.get("qb_new", 0) - h.get("qb_new", 0),
        (1 if hr >= 13 else 0) - (1 if ar >= 13 else 0),
        abs(TZ.get(g["h"], 0) - TZ.get(g["a"], 0)),
        1 if (TZ.get(g["a"], 0) - TZ.get(g["h"], 0)) <= -2 and hour <= 13 else 0,
        h.get("mr", 0.0) - a.get("mr", 0.0),
    ]


def game_archetypes(g, teams, model):
    """Archetyp-Tags eines Spiels - identisch zur Backtest-Definition."""
    x = feature_vector(g, teams, model)
    if x is None:
        return []
    tags = []
    tags.append("Heimfavorit" if x[0] > 60 else ("Gastfavorit" if x[0] < -60 else "Enges Spiel"))
    if g.get("dv") == 1:
        tags.append("Division")
    h, a = teams.get(g["h"], {}), teams.get(g["a"], {})
    if h.get("qb_new") or a.get("qb_new"):
        tags.append("QB-Neuling")
    if abs(g.get("hr", 7) - g.get("ar", 7)) >= 3:
        tags.append("Ruhe-Ungleichgewicht")
    if g.get("w", 99) <= 3:
        tags.append("Saisonstart")
    return tags


def edge_attribution(g, teams, model, p_model):
    """Zerlegt die Abweichung vom Markt in Feature-Beitraege.
    Rueckgabe: (edge in Punkten, dominante Quelle, Beitragsliste) oder None."""
    dh, da = g.get("mh"), g.get("ma")
    if not dh or not da:
        return None
    ih, ia = 1 / dh, 1 / da
    p_mkt = ih / (ih + ia)
    x = feature_vector(g, teams, model)
    if x is None:
        return None
    parts = []
    for i, f in enumerate(model["features"]):
        z = (x[i] - model["mean"][i]) / model["scale"][i] * model["coef"][i]
        parts.append((f, z))
    # Beitraege relativ zum neutralen Spiel (z=0) -> groesster Betrag = dominante Quelle
    parts.sort(key=lambda t: -abs(t[1]))
    top = parts[0][0]
    return {"edge": round(100 * (p_model - p_mkt), 1),
            "p_mkt": round(100 * p_mkt, 1),
            "src": top,
            "src_label": EDGE_SOURCES.get(top, {}).get("label", QUELLEN_LABEL.get(top, top)),
            "trust": EDGE_SOURCES.get(top, {}).get("trust", "unbekannt"),
            "parts": [[f, round(z, 3)] for f, z in parts[:4]]}




def sanity_checks(out, model, sched, teams, proj):
    """Prueft die Ergebnisse vor der Veroeffentlichung. Schlaegt eine Pruefung fehl,
    bricht der Lauf ab - besser keine neuen Daten als stille Fehler in der Bilanz."""
    problems = []

    elos = [t["elo"] for t in teams.values()]
    if not elos:
        problems.append("keine Team-Ratings")
    else:
        mean_elo = sum(elos) / len(elos)
        if abs(mean_elo - START) > 25:
            problems.append(f"Elo-Mittelwert {mean_elo:.1f} statt ~{START}")
        if min(elos) < 1000 or max(elos) > 2000:
            problems.append(f"Elo ausserhalb plausibler Grenzen ({min(elos):.0f}-{max(elos):.0f})")

    ohne_qb = [t for t, v in teams.items() if not v.get("qb_name")]
    if ohne_qb:
        problems.append(f"Teams ohne Starting-QB: {', '.join(sorted(ohne_qb))}")

    probs = []
    for g in sched:
        if g["hs"] is not None:
            continue
        p = predict_game(g, teams, model)
        if p is None:
            continue
        if not (0 < p < 1):
            problems.append(f"ungueltige Wahrscheinlichkeit {p} bei {g['a']}@{g['h']}")
            break
        probs.append(p)
    # Der Heimsieg-Anteil sagt erst bei vielen Spielen etwas. In den Playoffs
    # stehen zwei bis sechs offene Spiele im Plan, beim Super Bowl nur eines -
    # dort waere jeder Anteil "unplausibel" und der Lauf braeche ab.
    if len(probs) >= 10:
        heim = sum(1 for p in probs if p >= 0.5) / len(probs)
        if not (0.45 <= heim <= 0.80):
            problems.append(f"Heimsieg-Anteil unplausibel: {100*heim:.0f} %")
    if probs:
        if max(probs) > 0.97 or min(probs) < 0.03:
            problems.append(f"extreme Vorhersage ({100*min(probs):.1f} % / {100*max(probs):.1f} %)")

    if proj:
        siege = sum(p["w"] for p in proj.values())
        n_games = len([g for g in sched if g.get("w") and g["w"] <= LETZTE_SAISONWOCHE])
        if n_games and abs(siege - n_games) > max(4, n_games * 0.02):
            problems.append(f"Projektion summiert {siege:.1f} Siege statt {n_games}")
        po = sum(p["po"] for p in proj.values()) / 100
        if abs(po - 14) > 0.8:
            problems.append(f"Playoff-Summe {po:.1f} statt 14")

    quoten = [(g["mh"], g["ma"]) for g in sched if g.get("mh") and g.get("ma")]
    if quoten:
        vig = sum(1 / a + 1 / b for a, b in quoten) / len(quoten)
        if not (1.0 <= vig <= 1.15):
            problems.append(f"Quoten-Marge unplausibel: {100*(vig-1):.1f} %")

    try:
        raw = json.dumps(out, allow_nan=False)
        if "NaN" in raw or "Infinity" in raw:
            problems.append("ungueltige Zahlen im JSON")
    except (ValueError, TypeError) as e:
        problems.append(f"JSON nicht serialisierbar: {e}")

    if problems:
        print("PLAUSIBILITAETSPRUEFUNG FEHLGESCHLAGEN:")
        for p in problems:
            print(f"  - {p}")
        return False
    print("Plausibilitaetspruefung: alle Kontrollen bestanden")
    return True



def weekly_review(games_all, teams, model, season, duel_rows_path="data/vegas_duel.csv"):
    """Wertet den zuletzt gespielten Spieltag aus: welche Picks sassen, welche nicht,
    und aus welcher Kategorie stammten die Fehler."""
    import csv, os
    if not os.path.exists(duel_rows_path):
        return []
    locks = {}
    with open(duel_rows_path) as f:
        for r in list(csv.reader(f))[1:]:
            if len(r) >= 5:
                locks[r[0]] = r
    cur = games_all[(games_all["season"] == season) & games_all["home_score"].notna()]
    if not len(cur):
        return []
    last_week = int(pd.to_numeric(cur["week"], errors="coerce").max())
    wk = cur[pd.to_numeric(cur["week"], errors="coerce") == last_week]
    hits, misses = [], []
    tier_stat = defaultdict(lambda: [0, 0])
    src_stat = defaultdict(lambda: [0, 0])
    for _, g in wk.iterrows():
        if g["home_score"] == g["away_score"]:
            continue
        key = f"{last_week}-{g['away_team']}-{g['home_team']}"
        r = locks.get(key)
        if not r:
            continue
        winner = g["home_team"] if g["home_score"] > g["away_score"] else g["away_team"]
        ok = r[1] == winner
        try:
            p = float(r[4]) if len(r) > 4 and r[4] else None
        except ValueError:
            p = None
        tier = "BANK" if (p or 0) >= 0.70 else ("Münzwurf" if (p or 1) < 0.58 else "Mittelfeld")
        src = r[6] if len(r) > 6 and r[6] else "unbekannt"
        tier_stat[tier][0] += int(ok); tier_stat[tier][1] += 1
        src_stat[src][0] += int(ok); src_stat[src][1] += 1
        entry = (f"{g['away_team']} {int(g['away_score'])}:{int(g['home_score'])} {g['home_team']}",
                 r[1], f"{100*p:.0f} %" if p else "–", tier)
        (hits if ok else misses).append(entry)

    lines = []
    if hits or misses:
        n = len(hits) + len(misses)
        lines += ["", f"## Wochenauswertung – Woche {last_week}", "",
                  f"**{len(hits)} von {n} Picks korrekt ({100*len(hits)/n:.0f} %)**", ""]
        if misses:
            lines.append("Danebengelegen:")
            for txt, pick, prob, tier in misses:
                lines.append(f"- {txt} · getippt war {pick} ({prob}, {tier})")
            lines.append("")
        by_tier = " · ".join(f"{t}: {v[0]}/{v[1]}" for t, v in sorted(tier_stat.items()))
        lines.append(f"Nach Sicherheitsstufe – {by_tier}")
        by_src = " · ".join(f"{s}: {v[0]}/{v[1]}" for s, v in sorted(src_stat.items(), key=lambda x: -x[1][1]))
        lines.append(f"Nach Haupttreiber – {by_src}")
        lines.append("")
        lines.append("Aussagekraft: Einzelne Spieltage schwanken stark – zehn Spiele sagen wenig, "
                     "die Struktur der Fehler über mehrere Wochen dagegen viel. Interessant wird es, "
                     "wenn eine Stufe dauerhaft unter ihrem Backtest-Wert bleibt.")
    return lines

def qb_rangliste(teams, qb_lage, depth_qbs, qb_rating, qb_starts, qperf, pl,
                 model, season):
    """Export fuers QB-Ranking der Oberflaeche. Siehe Aufruf in main().

    Je Team: der Stammspieler ("starter"), sein Vertreter ("backup"), was ein
    Ausfall kostet, und - falls gemeldet - die Verletzung. Faellt der Starter
    aus, bleibt er im Ranking; "spielt" sagt, wer tatsaechlich rechnet.
    """
    stil_df = saison_df = None
    if pl is not None and len(pl):
        stil_df = pl[pl["season"] >= season - 1]
        saison_df = pl[pl["season"] == season]
        if not len(saison_df):
            saison_df = pl[pl["season"] == season - 1]
    verlauf = defaultdict(list)
    for (sa, wo, nm), v in sorted(qperf.items()):
        verlauf[nm].append(v)

    def zeilen(df, name):
        if df is None:
            return None
        d = df[df["player_display_name"] == name]
        if not len(d):
            ziel = norm_name(name)
            d = df[df["player_display_name"].map(norm_name) == ziel]
        return d if len(d) else None

    def summe(d, c):
        return float(d[c].fillna(0).sum()) if c in d else 0.0

    def stil(name):
        d = zeilen(stil_df, name)
        if d is None:
            return None
        att, car, sck = summe(d, "attempts"), summe(d, "carries"), summe(d, "sacks_suffered")
        out = {"spiele": int(len(d)), "att": int(att)}
        if att > 0:
            out["quote"] = round(100 * summe(d, "completions") / att, 1)
            out["ypa"] = round(summe(d, "passing_yards") / att, 1)
            if "passing_cpoe" in d:
                m = d["passing_cpoe"].notna() & (d["attempts"] > 0)
                if m.any():
                    out["cpoe"] = round(float((d.loc[m, "passing_cpoe"] * d.loc[m, "attempts"]).sum()
                                              / d.loc[m, "attempts"].sum()), 1)
        if att + sck + car > 0:
            out["lauf"] = round(100 * car / (att + sck + car), 1)
        return out

    def saison(name):
        """Klassische Saisonzahlen - das, was man im Fernsehen eingeblendet bekommt."""
        d = zeilen(saison_df, name)
        if d is None:
            return None
        att = summe(d, "attempts")
        return {"jahr": int(d["season"].iloc[0]), "spiele": int(len(d)),
                "yds": int(summe(d, "passing_yards")), "td": int(summe(d, "passing_tds")),
                "int": int(summe(d, "passing_interceptions")),
                "quote": round(100 * summe(d, "completions") / att, 1) if att else None,
                "lauf_yds": int(summe(d, "rushing_yards")), "lauf_td": int(summe(d, "rushing_tds"))}

    def spieler(name):
        if not name:
            return None
        w = qb_wert(qb_rating, qb_starts, name)
        v = verlauf.get(name)
        if v is None:
            ziel = norm_name(name)
            v = next((x for k, x in verlauf.items() if norm_name(k) == ziel), [])
        return {"n": name, "r": w["modell"], "roh": w["roh"], "starts": w["starts"],
                "neu": w["neu"], "form": round(float(np.mean(v[-4:])), 4) if v else None,
                "saison": saison(name), "stil": stil(name)}

    felder = ["elo", "off_epa", "def_epa", "cpoe", "inj", "qb", "qb_new"]
    schnitt = {f: float(np.mean([t_[f] for t_ in teams.values()])) for f in felder}
    schnitt["qb_new"] = 0

    def p_heim(t, qb):
        g = {"h": t, "a": "_LIGA", "w": 0, "hr": 7, "ar": 7, "t": ""}
        return predict_game(g, {t: dict(teams[t], qb=qb["r"], qb_new=qb["neu"]), "_LIGA": schnitt}, model)

    board = {}
    for t in teams:
        lage = qb_lage.get(t)
        if not lage:
            continue
        st = spieler(lage["stamm"])
        ersatz = lage.get("ersatz") or next(
            (n for n in depth_qbs.get(t, []) if norm_name(n) != norm_name(lage["stamm"])), None)
        bu = spieler(ersatz)
        eintrag = {"starter": st, "backup": bu, "ausfall": None,
                   "spielt": "backup" if lage.get("aktiv") else "starter",
                   "verletzt": lage.get("verletzt")}
        if bu is not None:
            p1, p2 = p_heim(t, st), p_heim(t, bu)
            if p1 is not None and p2 is not None:
                eintrag["p_mit"] = round(p1, 4)
                eintrag["ausfall"] = round(p1 - p2, 4)
        board[t] = eintrag
    return board


def predict_game(g, teams, model, adj_home=0, adj_away=0):
    """Siegwahrscheinlichkeit des Heimteams.

    Auf neutralem Platz ("n": 1) wird das Spiel zweimal gerechnet, einmal mit
    jedem Team als Gastgeber, und gemittelt. Damit faellt ALLES weg, was das
    Modell dem Heimteam gutschreibt - der Elo-Bonus, der Achsenabschnitt und die
    Ruhetage-Richtung -, ohne dass dafuer neu trainiert werden muss.
    """
    p1 = _predict_seite(g, teams, model, adj_home, adj_away)
    if not g.get("n") or p1 is None:
        return p1
    g2 = dict(g, h=g["a"], a=g["h"], hr=g.get("ar", 7), ar=g.get("hr", 7), n=0)
    p2 = _predict_seite(g2, teams, model, adj_away, adj_home)
    return p1 if p2 is None else (p1 + (1 - p2)) / 2


def _predict_seite(g, teams, model, adj_home=0, adj_away=0):
    h, a = teams.get(g["h"]), teams.get(g["a"])
    if not h or not a:
        return None
    hr, ar = g.get("hr", 7), g.get("ar", 7)
    hour = 99
    try:
        hour = int(str(g.get("t", ""))[:2])
    except (ValueError, TypeError):
        pass
    x = [
        (h["elo"] + adj_home) + model["home_adv_elo"] - (a["elo"] + adj_away),
        h.get("qb", 0) - a.get("qb", 0),
        h["off_epa"] - a["off_epa"],
        a["def_epa"] - h["def_epa"],
        h["cpoe"] - a["cpoe"],
        hr - ar,
        a.get("inj", 0) - h.get("inj", 0),
        a.get("qb_new", 0) - h.get("qb_new", 0),
        (1 if hr >= 13 else 0) - (1 if ar >= 13 else 0),
        abs(TZ.get(g["h"], 0) - TZ.get(g["a"], 0)),
        1 if (TZ.get(g["a"], 0) - TZ.get(g["h"], 0)) <= -2 and hour <= 13 else 0,
        h.get("mr", 0.0) - a.get("mr", 0.0),
    ]
    z = model["intercept"]
    for i, v in enumerate(x):
        z += model["coef"][i] * ((v - model["mean"][i]) / model["scale"][i])
    return 1 / (1 + math.exp(-z))


def write_history_and_report(line_moves_report, teams, sched, season, model, proj=None, duel=None, games_all_ref=None):
    import csv, os
    today = datetime.date.today().isoformat()

    hist_path = "data/elo_history.csv"
    rows = []
    if os.path.exists(hist_path):
        with open(hist_path) as f:
            rows = [r for r in csv.reader(f)][1:]
    rows = [r for r in rows if r and r[0] != today]
    for t, v in sorted(teams.items()):
        rows.append([today, t, str(round(v["elo"], 1))])
    with open(hist_path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["date", "team", "elo"])
        w.writerows(rows)

    dates = sorted({r[0] for r in rows})
    movers, baseline_date = [], None
    for d in reversed(dates):
        if (datetime.date.fromisoformat(today) - datetime.date.fromisoformat(d)).days >= 6:
            baseline_date = d
            break
    if baseline_date:
        base = {r[1]: float(r[2]) for r in rows if r[0] == baseline_date}
        movers = sorted(((t, teams[t]["elo"] - base[t]) for t in teams if t in base),
                        key=lambda x: -abs(x[1]))
        movers = [m for m in movers if abs(m[1]) >= 1][:6]

    upcoming = [g for g in sched if g["hs"] is None]
    week = min((g["w"] for g in upcoming), default=None)
    try:
        with open("data/ai_context.json") as f:
            ai_ctx = json.load(f).get("games", {})
    except (FileNotFoundError, json.JSONDecodeError):
        ai_ctx = {}
    lines = ["# Gridiron Wochenreport", "", f"Stand: {today} · Saison {season} · Modell trainiert auf {model['train_games']} Spielen ({model['trained']})", ""]
    if week is not None:
        lines += [f"## Woche {week} – Picks", ""]
        cur_day = None
        bank = ups = gegen = 0
        for g in [g for g in upcoming if g["w"] == week]:
            p = predict_game(g, teams, model)
            if p is None:
                continue
            fav, prob = (g["h"], p) if p >= 0.5 else (g["a"], 1 - p)
            dog = g["a"] if fav == g["h"] else g["h"]
            # Einordnung wie auf der Seite. Gemessen fuer das Kernmodell (AKTIV),
            # walk-forward 2016-2025 an 2671 Spielen: BANK 76,9 %, Muenzwurf 59,2 %,
            # und wenn das Modell einen anderen Sieger sieht als der Markt, nur 42,7 %.
            # Frueher hiessen die Muenzwuerfe hier "Upset-Alarm" - das waren sie nie.
            markt_fav = None
            if g.get("mh") and g.get("ma"):
                markt_fav = g["h"] if 1 / g["mh"] > 1 / g["ma"] else g["a"]
            tier = ""
            if markt_fav and markt_fav != fav:
                tier = " **[GEGEN DEN MARKT - historisch hatte der Markt 57 % recht]**"; gegen += 1
            elif prob >= 0.70:
                tier = " **[BANK]**"; bank += 1
            elif prob < 0.58:
                tier = " **[MÜNZWURF]**"; ups += 1
            if g["d"] != cur_day:
                lines.append(f"**{g['d']}**")
                cur_day = g["d"]
            ai_note = ""
            a = ai_ctx.get(f"{g['w']}-{g['a']}-{g['h']}")
            if a:
                gg = dict(g)
                p_ai = predict_game(gg, teams, model, a.get("ha", 0), a.get("aa", 0))
                if p_ai is not None:
                    fav_ai = g["h"] if p_ai >= 0.5 else g["a"]
                    prob_ai = max(p_ai, 1 - p_ai)
                    shown = prob_ai if fav_ai == fav else 1 - prob_ai
                    arrow = "▲" if shown > prob + 0.001 else ("▼" if shown < prob - 0.001 else "•")
                    ai_note = f" · KI {arrow} {shown*100:.0f} %"
            lines.append(f"- {NAMES.get(fav, fav)} über {NAMES.get(dog, dog)} – {prob*100:.0f} %{tier}{ai_note}")
        lines += ["", f"{bank} BANK-Picks (gemessen 76,9 %) · {ups} Münzwürfe (59,2 %) · "
                      f"{gegen} gegen den Markt (Modell dort nur 42,7 % - im Zweifel dem Markt folgen)", ""]
    else:
        lines += ["Keine offenen Spiele – Saison beendet.", ""]
    lines += ["## Elo-Bewegungen (letzte 7 Tage)", ""]
    if movers:
        for t, d in movers:
            arrow = "▲" if d > 0 else "▼"
            lines.append(f"- {arrow} {NAMES.get(t, t)}: {d:+.0f} (jetzt {teams[t]['elo']:.0f})")
    else:
        lines.append("Keine nennenswerten Bewegungen (oder Historie startet gerade erst).")
    try:
        lines += weekly_review(games_all_ref, teams, model, season)
    except Exception as e:
        print(f"  (Wochenauswertung uebersprungen: {e})")
    if proj:
        lines += ["", "## Saisonprojektion (10.000 Simulationen)", ""]
        top = sorted(proj.items(), key=lambda x: -x[1]["w"])[:8]
        for t, p in top:
            lines.append(f"- {NAMES.get(t, t)}: Ø {p['w']} Siege · Playoffs {p['po']} % · Division {p['dv']} %"
                         + (f" · Super Bowl {p['sb']} % · Titel {p['titel']} %" if "titel" in p else ""))
    if duel and duel["n"] > 0:
        lines += ["", "## Vegas-Duell", "",
                  f"Modell {duel['m']}/{duel['n']} ({100*duel['m']/duel['n']:.1f} %) vs. Vegas {duel['v']}/{duel['n']} ({100*duel['v']/duel['n']:.1f} %)"]
        if duel["dis_n"] > 0:
            lines.append(f"Bei Uneinigkeit ({duel['dis_n']} Spiele): Modell gewinnt {duel['dis_m']} ({100*duel['dis_m']/duel['dis_n']:.0f} %)")
        ai = duel.get("ai")
        if ai:
            lines.append(f"Modell+KI (Auto-Analyse): {ai['hit']}/{ai['n']} ({100*ai['hit']/ai['n']:.1f} %)")
        cal = duel.get("cal", {})
        if any(c["n"] > 0 for c in cal.values()):
            lines += ["", "### Kalibrierung (vorhergesagt vs. eingetreten)", ""]
            for b in ["50-58", "58-70", "70+"]:
                c = cal.get(b, {"n": 0})
                if c["n"] > 0:
                    drift = c["real"] - c["pred"]
                    flag = " ⚠" if abs(drift) > 8 and c["n"] >= 15 else ""
                    lines.append(f"- {b} %: {c['n']} Spiele · vorhergesagt Ø {c['pred']} % · eingetreten {c['real']} %{flag}")
            lines.append("")
            lines.append("Gut kalibriert = beide Werte nah beieinander. ⚠ = Drift über 8 Punkte bei genug Spielen – Modell prüfen.")
        clv = duel.get("clv", {"n": 0})
        if clv["n"] > 0:
            lines += ["", "### Closing Line Value", "",
                      f"Ø CLV: {clv['avg']:+.2f} Prozentpunkte · {clv['pos']} % der Picks schlagen die Schlusslinie ({clv['n']} Spiele)",
                      "",
                      "CLV misst, ob sich der Markt nach unserem eingefrorenen Pick in unsere Richtung bewegt. Dauerhaft über 0 = echte Kante, unabhängig vom Glück einzelner Ergebnisse. Profis vertrauen dieser Zahl mehr als der Trefferquote."]
    elif duel is not None:
        lines += ["", "## Vegas-Duell", "", "Startet, sobald Quoten fuer kommende Spiele verfuegbar sind."]
    lines += ["", "---", "*Automatisch generiert von der Gridiron-Pipeline.*"]
    with open("REPORT.md", "w") as f:
        f.write("\n".join(lines) + "\n")
    print(f"OK: REPORT.md geschrieben (Woche {week}, {len(movers)} Elo-Bewegungen)")




def ki_protokoll(games_all, teams, model, season, path="data/ki_protokoll.csv"):
    """Friert fuer jedes Spiel den Modell+KI-Tipp ein - im selben Moment wie den Modell-Pick.

    Die KI-Kontextanalyse (ai_context.py) liefert Elo-Anpassungen je Spiel. Sie
    fliessen NICHT in die offiziellen Picks ein; deren Bilanz misst das Modell.
    Damit sich trotzdem pruefen laesst, ob die Recherche etwas taugt, wird hier
    zum Lock-Zeitpunkt festgehalten:

        p_model   Heim-Siegwahrscheinlichkeit ohne KI
        p_ki      Heim-Siegwahrscheinlichkeit mit den KI-Anpassungen dieses Moments
        p_markt   entvigte Marktwahrscheinlichkeit Heim in diesem Moment
        ha, aa    die verwendeten Anpassungen, ki_datum deren Stand

    Eine Zeile wird geschrieben, sobald der Pick in vegas_duel.csv auf "fix" steht,
    und danach nie wieder veraendert. Ausgewertet wird mit ki_test.py.
    """
    import csv, os
    try:
        with open("data/ai_context.json") as f:
            ki = json.load(f).get("games", {})
    except (FileNotFoundError, json.JSONDecodeError, AttributeError):
        ki = {}
    duell = {}
    if os.path.exists("data/vegas_duel.csv"):
        with open("data/vegas_duel.csv") as f:
            for r in list(csv.reader(f))[1:]:
                if len(r) > 7:
                    duell[r[0]] = r
    zeilen = {}
    if os.path.exists(path):
        with open(path) as f:
            for r in list(csv.reader(f))[1:]:
                if r:
                    zeilen[r[0]] = r
    neu = 0
    jetzt = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="minutes")
    for _, g in games_all[games_all["season"] == season].iterrows():
        key = f"{int(g['week'])}-{g['away_team']}-{g['home_team']}"
        if key in zeilen or pd.notna(g["home_score"]):
            continue
        d = duell.get(key)
        if not d or d[7] != "fix":
            continue                              # erst mit dem Modell-Pick zusammen einfrieren
        gg = _spiel(g)
        adj = ki.get(key) or {}
        ha, aa = int(adj.get("ha", 0) or 0), int(adj.get("aa", 0) or 0)
        p_model = predict_game(gg, teams, model)
        p_ki = predict_game(gg, teams, model, ha, aa)
        p_markt = market_prob(g, g["home_team"])
        if p_model is None or p_ki is None:
            continue
        zeilen[key] = [key, jetzt, adj.get("date", ""), ha, aa,
                       f"{p_model:.4f}", f"{p_ki:.4f}",
                       f"{p_markt:.4f}" if p_markt is not None else ""]
        neu += 1
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["key", "locked", "ki_datum", "ha", "aa", "p_model", "p_ki", "p_markt"])
        w.writerows(zeilen.values())
    if neu:
        print(f"  KI-Protokoll: {neu} Spiele neu eingefroren ({len(zeilen)} insgesamt)")


def ki_bilanz(games_all, season, path="data/ki_protokoll.csv"):
    """Laufende Abrechnung Modell gegen Modell+KI - nur Spiele, an denen die KI etwas geaendert hat.

    Das ist ein Zwischenstand fuer die Seite, kein Test. Ob die KI traegt,
    entscheidet ki_test.py - und erst bei genug Spielen.
    """
    import csv, os
    if not os.path.exists(path):
        return None
    prot = {}
    with open(path) as f:
        for r in list(csv.reader(f))[1:]:
            if len(r) >= 7:
                prot[r[0]] = r
    n = m_hit = k_hit = wechsel = wechsel_k = 0
    ll_m = ll_k = 0.0
    for _, g in games_all[games_all["season"] == season].iterrows():
        if pd.isna(g["home_score"]) or g["home_score"] == g["away_score"]:
            continue
        key = f"{int(g['week'])}-{g['away_team']}-{g['home_team']}"
        r = prot.get(key)
        if not r or (int(r[3] or 0) == 0 and int(r[4] or 0) == 0):
            continue                              # ohne Anpassung sind beide Tipps identisch
        y = 1.0 if g["home_score"] > g["away_score"] else 0.0
        pm, pk = float(r[5]), float(r[6])
        n += 1
        m_hit += int((pm >= 0.5) == (y == 1.0))
        k_hit += int((pk >= 0.5) == (y == 1.0))
        ll_m -= y * math.log(max(pm, 1e-9)) + (1 - y) * math.log(max(1 - pm, 1e-9))
        ll_k -= y * math.log(max(pk, 1e-9)) + (1 - y) * math.log(max(1 - pk, 1e-9))
        if (pm >= 0.5) != (pk >= 0.5):
            wechsel += 1
            wechsel_k += int((pk >= 0.5) == (y == 1.0))
    if not n:
        return None
    return {"n": n, "m": m_hit, "k": k_hit,
            "ll_m": round(ll_m / n, 4), "ll_k": round(ll_k / n, 4),
            "wechsel": wechsel, "wechsel_k": wechsel_k}


if __name__ == "__main__":
    main()
