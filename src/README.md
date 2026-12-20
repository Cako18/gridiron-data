# src/ - Frontend

## Stand

Die urspruengliche Quelle ging verloren; im Repo lag nur das fertige
Bundle. `nfl-predictor.jsx` ist der Neuaufbau, und er ist noch nicht
fertig.

Alle acht Tabs sind gebaut und gegen echte Daten in Chromium
gerendert, ohne Konsolenfehler.

| Tab | Inhalt |
|---|---|
| Spielplan | Wochenwahl, Wochenvorschau, Bilanz gegen Vegas, Markierungen BANK / Muenzwurf / Gegen den Markt mit Legende |
| Live | ESPN-Feed alle 45 s, WP-Balken und -Kurve, Kipp-Hinweis, Fuehrungswechsel, Tipp-Haekchen, kommende Spiele aus Feed und Spielplan, Vorbereitungsspiele als Mechaniktest |
| Matchup | Prognose, Edge-Attribution, KI-Kontext, Marktbewegung, Ligavergleich, Spieltyp, Aufstellungs-Duell (Offense gegen Defense, Seitentausch, Ausfall-Last) |
| Tippschein | EV je Tipp, Risikomischung, Poisson-Binomial-Verteilung, Gesamtquote |
| Vegas-Duell | Bilanz, CLV, Kalibrierung mit Signifikanztest, Modell gegen Modell+KI, Merkmalsguete, bester Call |
| Elo-Ranking | Sortierung nach Elo/Offense/Defense, Elo-Verlauf, Projektion, QB mit Verletzungsmarke |
| QB-Ranking | Starter nach Modellwert/Ausfall/Form, Saisonzahlen, Stil, Vertreter; verletzter Starter bleibt durchgestrichen stehen, der Vertreter bekommt eine eigene Zeile |
| Playoffs | Drei Titelfavoriten, je Conference alle Teams ab 0,5 % Playoff-Chance mit Playoffs / Freilos / Divisional / Conference-Finale / Super Bowl / Titel und haeufigstem Setzplatz |

### Bewusst nicht uebernommen

| Was | Warum |
|---|---|
| Einzelanalyse per Claude-API | Der Aufruf im alten Bundle sendet keinen `x-api-key`. Auf GitHub Pages schlaegt er immer fehl - toter Code. (Immerhin: es liegt damit auch kein Schluessel im oeffentlichen Bundle.) |
| Archetyp-Korrelationen | `Saisonstart` korreliert mit 0,72 zu `Heimfavorit` und 0,70 zu `Enges Spiel` - weil die Marke frueh in der Saison auf jedes Spiel zutrifft. Ein Artefakt, keine Erkenntnis. |

**Live laeuft `app32.js`** (seit 20.12.2026 abends: Tab Playoffs mit Bracket-Simulation; davor `app31.js` mit Playoff-Wochen, neutralem Platz und Hinweis zu Woche 18, davor `app30.js` seit 01.11.2026 mit Prognose = Quote, Früh-Schein und Markt-Rating; TV-Look seit 22.09.2026, `app29.js` ist geloescht). Der Neuaufbau ging
am selben Tag als `app27.js` online, vorgezogen fuer das QB-Ranking. Der
Seite-an-Seite-Vergleich mit identischem Feed
(`pruef/vergleich2.mjs`) war bestanden. Zwei Abweichungen zur alten Seite
sind gewollt:

- **Live-Balken:** die neue Seite nutzt die korrigierte Live-Formel (unten).
- **Tipp-Haekchen:** die neue Seite nimmt den eingefrorenen Pick, die alte
  rechnet ihn nachtraeglich mit dem heutigen Modell aus.

Den Live-Tab am echten ESPN-Feed hat noch niemand gesehen - beim ersten
Spieltag hinschauen. Zurueck zur alten Optik: in `index.html` `app27.js`
eintragen, zur ganz alten Seite `app26.js`.

### Optik (TV-Look)

- Schriften (Barlow Condensed, Inter, IBM Plex Mono) laedt `GlobalStil` von
  Google Fonts. Vorher standen sie nur im Code und wurden nie geladen - die
  Seite lief in der Systemschrift.
- Teamfarben gehen durch `hell()`: zu dunkle Vereinsfarben (HOU, NE, NYG)
  werden fuer Balken und Linien aufgehellt, sonst verschwinden sie auf dem
  dunklen Grund. Die Team-Kaestchen (`TeamChip`) behalten die Originalfarbe.
- Anstosszeiten stehen in deutscher Zeit, der Spielplan ist nach deutschen
  Tagen gruppiert (Donnerstagabend US = Freitag 02:15).
- Die Tests leiten Google Fonts auf eine leere Antwort um, weil der
  Test-Container keine Verbindung dorthin hat. Wochen-Knoepfe heissen fuer
  Tests `Woche N` (aria-label), die Spielauswahl im Matchup ist eine
  Chip-Leiste mit dem vollen Namen im aria-label.

## Bauen

```bash
cd src
npm install
node build.mjs              # -> ../app_next.js  (Probe, nicht verlinkt)
node build.mjs app27.js     # -> ../app27.js     (scharf)
```

Der Dateiname wechselt bei jeder Version mit Absicht: Safari haelt
gleichnamige Bundles hartnaeckig im Cache. Nach einem scharfen Bau muss
`index.html` auf den neuen Namen zeigen.

`jsx: "automatic"` in `build.mjs` ist nicht optional - fehlt es, wirft
das Bundle zur Laufzeit `React is not defined`.

## Pruefungen

| Skript | Prueft | Wann |
|---|---|---|
| `pruef/kreuzprobe.py` | Rechnet die Oberflaeche jedes Spiel exakt wie `predict_game()` der Pipeline? 4000 Zufallsspiele, jedes vierte auf neutralem Platz, kuenstliche Koeffizienten fuer alle Merkmale. Vergleicht `predictGame()` (mit Mittelung bei neutralem Platz). | nach jeder Aenderung an `features()` oder `predict_game()` |
| `pruef/alle.mjs` | Rendern alle sieben Tabs ohne Konsolenfehler? | vor jedem scharfen Build |
| `pruef/qb.mjs` | QB-Ranking mit Daten und mit altem Export ohne `qbs` | nach Aenderungen am QB-Tab |
| `pruef/vergleich2.mjs` | Zeigen alte und neue Seite bei gleichem Feed dasselbe? | bis zur Umstellung |
| `../schein_test.py` | Schlaegt die Auswahl des Wochenscheins den stumpfen Vergleich? | ab etwa 40 abgerechneten Wetten |
| `../pruefung.py` | Stimmt die Merkmalsauswahl noch? Ablation und Kalibrierung, walk-forward | laeuft monatlich per Workflow |
| `../live_test.py` | Trifft die Live-Formel echte Spielverlaeufe? | nach Aenderungen an `liveWP()` |

Alle `.mjs`-Tests brauchen `npm install playwright` und die Daten aus
`data/` in `pruef/` kopiert.

## Rendertest

```bash
npm install playwright
node pruef/run.mjs
```

Startet einen lokalen Server, faengt die GitHub-Abrufe ab und bedient
sie aus `pruef/app_data.json` und `pruef/model.json` (beide vorher aus
`data/` kopieren), rendert die Seite in Chromium und meldet Tage,
Spiele, Tabs, Bilanzzeile und jeden Konsolenfehler. Ein Screenshot
landet unter `pruef/geruest.png`.

Das ist der Massstab: Ein Tab gilt als fertig, wenn er dasselbe zeigt
wie die Produktionsseite - nicht, wenn er gut aussieht.

## Datenvertrag

Die App liest zwei Dateien von `raw.githubusercontent.com`:

**`app_data.json`**

| Feld | Inhalt |
|---|---|
| `generated` | Zeitstempel des Pipelinelaufs |
| `schedule[]` | `w` Woche, `d` Datum, `t` Anstoss (ET), `a`/`h` Teams, `ar`/`hr` Ruhetage, `dv` Divisionsspiel, `as`/`hs` Punkte (`null` = offen), `mh`/`ma` Quoten, `n` neutraler Platz (1 = kein Heimvorteil; Super Bowl, Auslandsspiele). Wochen 19-22 = Wildcard, Divisional, Conference, Super Bowl |
| `teams{}` | `elo`, `off_epa`, `def_epa`, `cpoe`, `inj`, `qb`, `qb_new`, `qb_name`, `mr` (Markt-Rating, seit Nov. 2026), `qb_verletzt` |
| `picks{}` | eingefrorene Prognosen: `pick`, `p`, `vp`, `pm`, `src`, `st` (`fix` = festgeschrieben) |
| `analysis{}` | je Spiel: `tags`, `sd`, `conf`, `edge`, `arch_hit` |
| `schein{}` | Wochenschein: `tipps[]` (`pick`, `p`, `p_markt`, `quote`, `ev`, `ev_markt`, `einsatz`, `gruende[]`, `fix`), `ev_summe`, `ev_markt_summe`, `regeln`, `bilanz` (schein gegen vergleich) |
| `frueh{}` | Früh-Messung: `n`, `korr`, `t`, `bewegung` (Punkte zur Modellseite), `zu_uns`/`weg` (%), `wetten` (`n`, `treffer`, `roi`, `bewegung`), `offen[]` (aktueller Früh-Schein mit `quote`, `quote_jetzt`, `p_modell`, `p_markt`, `p_markt_jetzt`), `regeln` (mit `sperrwochen`: Wochen ohne Früh-Schein und ohne Messung, derzeit `[18]`) |
| `ki_bewegung{}` | `n`, `gesamt`, `bewegung` (Punkte in KI-Richtung), `mit_ki`/`gegen_ki` (%), `t` |
| `qbs{}` | je Team `starter` und `backup` (`n` Name, `r` Modellwert, `roh` Rohwert, `starts`, `neu`, `form`, `stil`), `ausfall` = Siegchance mit minus ohne Starter, `p_mit` |
| `duel{}` | Bilanz gegen den Markt, Kalibrierung, CLV, `ki` = Zwischenstand Modell gegen Modell+KI |
| `proj{}` | je Team: `w` erwartete Siege (nur Hauptrunde), `po` Playoffs %, `dv` Division %, `bye` Freilos %, `r2` Divisional-Runde %, `cf` Conference-Finale %, `sb` im Super Bowl %, `titel` %, `konf` AFC/NFC, `platz`/`platz_p` haeufigster Setzplatz und wie oft. Ohne `titel` (alter Export) zeigt der Playoff-Tab einen Hinweis |
| `line_moves{}`, `depth{}`, `lineups{}` | Zusatzdaten der uebrigen Tabs |

**`model.json`**: `features`, `mean`, `scale`, `coef`, `intercept` -
die logistische Regression, nachgerechnet in `predictHome()`. Alle Aufrufe laufen ueber `predictGame()`: bei `n = 1` rechnet es das Spiel in beide Richtungen und nimmt den Mittelwert, genau wie `predict_game()` in der Pipeline.

## Regeln, die aus Fehlern stammen

1. **Eingefrorene Picks haben Vorrang.** Ein Spiel mit `st == "fix"`
   wird nie neu gerechnet. Sonst misst die Bilanz das Modell von heute
   an Spielen von gestern - und sieht viel zu gut aus.
2. **Die Wochenwahl ist datengetrieben:** immer die niedrigste Woche
   mit offenen Spielen. Nichts hart kodieren.
3. **Werte werden gegen die Liga normiert, nicht gegeneinander.** Im
   Matchup-Vergleich sahen 1410 und 1513 Elo gegeneinander normiert fast
   gleich aus, weil die Absolutwerte nah beieinander liegen. Gegen die
   Liga gemessen sind das Rang 30 und Rang 16 - und genau das ist die
   Information. Der Rang steht deshalb an jedem Wert.
4. **Merkmale nie aus dem Gedaechtnis nachbauen, sondern gegen die Pipeline
   pruefen - mit Zufallswerten.** Der erste Entwurf rechnete "QB ohne
   Historie" verkehrt herum (Heim minus Gast statt Gast minus Heim) und
   begrenzte die Ruhetage auf +-7, was die Pipeline nicht tut. 16 echte
   Spiele stimmten trotzdem, weil gerade kein Team einen QB ohne Historie
   hatte. `pruef/kreuzprobe.py` haette es sofort gefunden.
5. **Keine Merkmale auf 0 setzen, weil sie "wohl egal" sind.** Der erste
   Entwurf liess die beiden Reisemerkmale weg. Bei Seattle in Washington
   lag die Vorab-Prognose dadurch 5,7 Punkte daneben. Aufgefallen ist es
   erst im Vergleich mit dem alten Bundle.
6. **Der Tipp eines beendeten Spiels ist der eingefrorene Pick.** Die alte
   Live-Seite rechnete ihn nachtraeglich mit dem heutigen Modell aus -
   derselbe Rueckschaufehler, der einmal die Wochenbilanz geschoent hat.
7. **Rauschen wird als Rauschen ausgewiesen.** Die Kalibrierungstabelle
   rechnet je Band einen zweiseitigen Binomialtest und schreibt das
   Ergebnis hin. Bei zehn Spielen sieht "gesagt 55 %, real 75 %"
   dramatisch aus und ist p = 0,25 - also nichts. Eine Seite, die solche
   Zahlen hervorhebt, erzieht ihren Leser zu Fehlschluessen.

8. **Training und Vorhersage muessen dieselbe Regel sehen.** Im Training
   bekommt ein QB mit weniger als drei Starts den Ersatzwert -0,06, egal wie
   seine ersten Spiele liefen. Die Pipeline nahm fuer die Vorhersage bis
   September 2026 trotzdem sein rohes Rating - ein Wert, den das Modell fuer
   solche Spieler nie gesehen hatte. Seitdem rechnen beide ueber
   `qb_wert()`. Das QB-Ranking zeigt den Rohwert nur zusaetzlich an.

9. **Ein verletzter Starter wird nur mit frischem Bericht ersetzt.** Der
   Depth Chart fuehrte in Woche 2/2026 Penix, Murray und Darnold weiter auf
   Rang 1, obwohl alle drei "Out" waren. Die Pipeline rechnet bei "Out" mit
   dem ersten gesunden QB dahinter - aber nur, wenn der Bericht fuer die
   anstehende Woche gilt. Dienstags liegt noch der Bericht der gespielten
   Woche vor; dann zeigt die Seite "Out Woche N" und rechnet mit dem
   Starter weiter. Doubtful ersetzt nicht: in Woche 2/2026 stand Tagovailoa
   so im Bericht, gespielt hat Cooper Rush - Doubtful ist also auch fuer den
   Ersatz ein Ausschlussgrund, nur notfalls wird so einer gewaehlt.

10. **Die Prognose ist die Quote, das Modell die zweite Meinung.** Über zehn
    Jahre traf der Markt 66,5 %, das Modell 64,5 %, und Modell plus Quote war
    nicht besser als die Quote allein. Eine Seite, die die schlechtere Zahl groß
    zeigt, führt ihre Leser in die Irre. BANK und Münzwurf beziehen sich deshalb
    auf die Prognose; „Modell dagegen" markiert, wo das Modell einen anderen
    Sieger sieht. `prognose()` in `nfl-predictor.jsx`.

## Altbestand

- `app26.readable.js` - das laufende Bundle, mit Prettier entzerrt.
  Nachschlagewerk, keine Arbeitsgrundlage.
- `nfl-predictor.2026-07-21.jsx` - letzte erhaltene echte Quelle,
  507 Zeilen. Kennt Elo-Ranking, Upsets, Bilanz; alles Spaetere fehlt.

**Regel fuer die Zukunft: die Quelle gehoert ins Repo, nicht nur das
Bundle.**

## Behoben: Die Live-Kurve startete zu nah an 50 %

Beim Anpfiff ist nichts passiert; die Live-Wahrscheinlichkeit muss also genau
der Vorab-Prognose entsprechen. Die alte Umrechnung
`16 * log10(p / (1 - p))` zog jede Kurve 5 bis 7 Punkte Richtung 50 %
(Green Bay: Prognose 77,5 %, Kurve 70,5 %).

Seit September 2026 gilt `liveStreuung(1) * normInv(p)`: beim Anpfiff genau
die Prognose. Geprueft mit `../live_test.py` an 269.461 Spielzustaenden aus
1594 Spielen, angepasst an 2019-21, geprueft an 2022-24:

| Variante | LogLoss |
|---|---|
| alt, 16 * log10 | 0,4735 |
| neu, konsistent | 0,4679 |
| Faktor frei angepasst | 0,4666 |
| alle Konstanten frei | 0,4676 |

Die Verbesserung ist belegt (Bootstrap ueber Spiele, 95 %: -0,0092 bis
-0,0021). Die uebrigen Konstanten (Streuung, Ballbesitz) blieben: sie neu
anzupassen machte das Ergebnis ausserhalb der Stichprobe schlechter. Die
frei angepasste Variante ist minimal besser, braucht aber eine zusaetzliche
Konstante und trifft beim Anpfiff nicht mehr exakt die Prognose.

Die JavaScript-Fassung ergibt auf denselben 136.458 Testzustaenden exakt
denselben LogLoss (0,4679) wie der Python-Test.
