# Selbstpruefung 2027-01-02

Getestet walk-forward auf 2677 Spielen der Saisons 2017-2026: jede Saison wurde mit einem Modell vorhergesagt, das nur die Jahre davor kannte.

Aktives Modell: elo_diff, qb_diff, inj_diff, mkt_diff

LogLoss 0.6202, Treffer 65.4 %

Markt auf denselben 2676 Spielen: LogLoss 0.6073 gegen 0.6204 fuer das Modell, Treffer 66.7 %.

## Merkmale

Negative Differenz heisst: die Aenderung waere besser. Geurteilt wird nur,
wenn das 95 %-Intervall die Null nicht enthaelt.

| Merkmal | Rolle | Differenz | 95 %-Intervall | Urteil |
|---|---|---|---|---|
| `elo_diff` | aktiv | +0.00258 | -0.00080 bis +0.00596 | kein Unterschied |
| `qb_diff` | aktiv | +0.00321 | +0.00067 bis +0.00572 | so lassen (belegt) |
| `off_diff` | aus | +0.00015 | -0.00047 bis +0.00080 | kein Unterschied |
| `def_diff` | aus | +0.00021 | +0.00005 bis +0.00037 | so lassen (belegt) |
| `cpoe_diff` | aus | -0.00016 | -0.00188 bis +0.00156 | kein Unterschied |
| `rest_diff` | aus | -0.00019 | -0.00129 bis +0.00096 | kein Unterschied |
| `inj_diff` | aktiv | +0.00400 | +0.00101 bis +0.00695 | so lassen (belegt) |
| `qb_new_diff` | aus | -0.00018 | -0.00102 bis +0.00068 | kein Unterschied |
| `bye_diff` | aus | -0.00016 | -0.00126 bis +0.00088 | kein Unterschied |
| `tz_shift_away` | aus | -0.00065 | -0.00170 bis +0.00042 | kein Unterschied |
| `west_early_away` | aus | -0.00015 | -0.00089 bis +0.00057 | kein Unterschied |
| `mkt_diff` | aktiv | +0.00280 | -0.00091 bis +0.00638 | kein Unterschied |

## Kalibrierung

| Band | n | gesagt | real |
|---|---|---|---|
| 50-58 % | 719 | 54.0 % | 52.2 % |
| 58-70 % | 978 | 63.8 % | 63.7 % |
| 70+ % | 980 | 79.2 % | 76.9 % |

## Empfehlung

Nichts aendern. Es wurde keine belegte Verbesserung gefunden.

Umgesetzt wird nichts automatisch: `AKTIV` in `update_data.py` aendert ein Mensch.
