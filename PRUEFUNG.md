# Selbstpruefung 2026-12-03

Getestet walk-forward auf 2672 Spielen der Saisons 2016-2025: jede Saison wurde mit einem Modell vorhergesagt, das nur die Jahre davor kannte.

Aktives Modell: elo_diff, qb_diff, inj_diff, mkt_diff

LogLoss 0.6214, Treffer 64.9 %

Markt auf denselben 2671 Spielen: LogLoss 0.6082 gegen 0.6216 fuer das Modell, Treffer 66.5 %.

## Merkmale

Negative Differenz heisst: die Aenderung waere besser. Geurteilt wird nur,
wenn das 95 %-Intervall die Null nicht enthaelt.

| Merkmal | Rolle | Differenz | 95 %-Intervall | Urteil |
|---|---|---|---|---|
| `elo_diff` | aktiv | +0.00247 | -0.00080 bis +0.00571 | kein Unterschied |
| `qb_diff` | aktiv | +0.00346 | +0.00080 bis +0.00607 | so lassen (belegt) |
| `off_diff` | aus | +0.00013 | -0.00051 bis +0.00078 | kein Unterschied |
| `def_diff` | aus | +0.00027 | +0.00006 bis +0.00049 | so lassen (belegt) |
| `cpoe_diff` | aus | -0.00031 | -0.00213 bis +0.00144 | kein Unterschied |
| `rest_diff` | aus | -0.00011 | -0.00123 bis +0.00100 | kein Unterschied |
| `inj_diff` | aktiv | +0.00269 | -0.00037 bis +0.00570 | kein Unterschied |
| `qb_new_diff` | aus | +0.00001 | -0.00082 bis +0.00088 | kein Unterschied |
| `bye_diff` | aus | -0.00021 | -0.00127 bis +0.00090 | kein Unterschied |
| `tz_shift_away` | aus | -0.00049 | -0.00155 bis +0.00058 | kein Unterschied |
| `west_early_away` | aus | +0.00012 | -0.00065 bis +0.00093 | kein Unterschied |
| `mkt_diff` | aktiv | +0.00309 | -0.00048 bis +0.00681 | kein Unterschied |

## Kalibrierung

| Band | n | gesagt | real |
|---|---|---|---|
| 50-58 % | 728 | 53.9 % | 51.2 % |
| 58-70 % | 963 | 63.7 % | 62.7 % |
| 70+ % | 981 | 79.1 % | 77.1 % |

## Empfehlung

Nichts aendern. Es wurde keine belegte Verbesserung gefunden.

Umgesetzt wird nichts automatisch: `AKTIV` in `update_data.py` aendert ein Mensch.
