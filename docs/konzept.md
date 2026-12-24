
# CableRoute – Konzept

**Waypoint-basierte Kabelplanung in Blender für Gastspiele und kleine Produktionen.**
Kabel nicht als Tabellennummer, sondern als real im Raummodell geführte Kurve mit automatisch berechneter Länge.

## 1. Problemstellung

- THEAtris gastiert an Wochenenden in fremden, leeren Räumen; Kabellängen lassen sich vorab schwer bestimmen.
- Erfahrungswert: Es fehlen in der Regel ~10 m pro Run, weil beim Messen Abhängungen, Umwege und Bodenläufe fehlen.
- Kommerzielle Tools (Vectorworks Spotlight) lösen das mit physisch simulierten Kabeln, kosten aber ~1.800 €/Jahr – für einen spendenbasierten Verein kein Thema.
- Vorhanden: Raum- und Bühnenmodell in Blender (inkl. BlenderDMX-Setup mit GDTF-Fixtures). CableRoute setzt genau hier an.

## 2. Ziel und Nutzen

Ein freies Blender-Addon, mit dem Kabelverläufe **durch Klicks entlang der Raumgeometrie** gezeichnet werden. Das Tool:

1. Erzeugt pro Kabel eine Kurve, die sich physikalisch plausibel verhält (Durchhang in der Luft, Anliegen an Flächen, saubere Vertikalläufe).
2. Berechnet daraus die **gesamte Kabellänge inkl. Schlaffaktor**.
3. Teilt den Bedarf in **Normallängen** (z. B. 5/10/15 m) auf und exportiert eine Kabelliste (CSV/Tabelle).
4. Nutzt ausschließlich Blenders normale Bearbeitungswerkzeuge (Edit-Modus, G, X, Strg+Z) – keine Sonderbedienlogik.

## 3. Bedienung (User Flow)

1. **CableRoute-Modus aktivieren** (Toolbar-Werkzeug oder Shortcut).
2. **Kabeltyp wählen**: z. B. Multicore/Strom, DMX/Data, dim2fix. Neue Kabelnummer wird automatisch vergeben (K-01, K-02 …).
3. **Klicken**: jeder Klick setzt einen Wegpunkt (Anker) auf die Raumgeometrie. Reihenfolge: Start (Distro/Pult) → Zwischenpunkte → Ende (Fixture/Position).
4. Das Tool klassifiziert automatisch, was **zwischen zwei Wegpunkten** passiert (siehe Abschnitt 4) und baut die Kurve entsprechend.
5. **Bearbeiten**: jederzeit. Kurve selektieren → Edit-Modus (Tab) → Wegpunkte wie gewohnt verschieben (G), löschen (X/Entf), nachträglich einfügen (Strg+Klick). Kabelgeometrie und Länge berechnen sich live neu. Strg+Z funktioniert wie überall in Blender.
6. **Abschluss**: Button "Kabelliste exportieren" erzeugt die Tabelle.

## 4. Segmenttypen zwischen zwei Wegpunkten

Das Herzstück: das Tool entscheidet pro Teilstrecke anhand der Geometrie, wie sich das Kabel verhält.

| Segmenttyp | Erkennung / Bedingung | Verhalten |
| --- | --- | --- |
| **Freie Spann** (Luft) | Beide Anker in der Luft, kein Bodenkontakt dazwischen | Kettenlinie (Catenary) mit einstellbarem Durchhang; Durchhang clampen, wenn der Scheitel den Boden berühren würde → Segment teilt sich in zwei Catenaries mit Bodenberührung |
| **Bodenlauf** | Beide Anker am Boden (oder Pegel gleich) | Kabel liegt auf der Bodengeometrie auf, folgt ihr (auch bei Treppen/Stufen), minimaler Wellenschlag als Reserve |
| **Wand-/Flächenlauf** | Anker auf einer Wand/einer Fläche | Kabel läuft **auf der Fläche entlang** (Raycast-Projektion), nicht durch sie hindurch; um Vorsprünge herum, wenn ein Zwischenpunkt sie anzeigt |
| **Vertikalabhang** | Anker näherungsweise lotrecht übereinander | Reine Fallstrecke, geradlinig (kein Durchhang nötig), z. B. Trussabhang zur Leuchte |

- **Snapping**: Wegpunkte werden per Raycast auf die Meshes des Raummodells projiziert (Boden, Wände, Traversen). Ungefähres Klicken genügt; das Tool kennt die Zielfläche und den Flächen-Typ (Boden/Wand/Truss).
- **Vorgabe "Physik" ohne Physik**: keine Cloth-Simulation (nicht deterministisch, langsam), sondern parametrische Kettenlinie + Flächenprojektion. Sieht identisch aus, liefert aber reproduzierbare Längen – für Planung besser als echte Simulation.

## 5. Längenberechnung und Ausgabe

- **Rohe Länge** = Summe aller Segmentlängen aus der Kurvengeometrie (Blender liefert Kurvenlängen exakt).
- **Schlaffaktor** (Einstellung im Panel, Standard z. B. 1,15) deckt Leitungsschleifen, Reserven und "die 10 m Puffer"-Erfahrung ab; pro Kabeltyp überschreibbar.
- **Normallängen-Aufteilung**: berechnete Länge wird in verfügbare Standardlängen zerlegt (z. B. 15 m + 5 m statt 18 m Einzellänge), konfigurierbar pro Inventar.
- **Export (CSV/LibreOffice-tauglich)**, eine Zeile pro Kabel:
  `Kabel-ID | Typ | Von | Nach | Wegpunkte | Roh-Länge | Länge mit Faktor | Aufteilung (z. B. 2×10m + 1×5m) | Notiz`
- Optional zusätzlich: Summary pro Kabeltyp (wie viele 10m-Strom, wie viele DMX-Läufe) direkt als Packliste fürs Gastspiel.

## 6. Datenmodell und Umsetzung

- **Pro Kabel eine Blender-Curve** (nur Ankerpunkte gespeichert). Die sichtbare Kettenlinien-/Flächenform wird per **Geometry Nodes oder Python** aus den Ankern abgeleitet, nicht gespeichert – Folge: Anker verschieben/löschen aktualisiert die Form automatisch.
- **Custom Properties** an der Kurve: Kabel-ID, Typ, Schlaffaktor, Notiz. Damit bleiben alle Daten in der .blend-Datei, kein externes Format nötig.
- **Modaler Operator** für den Klick-Modus (Raycast, Segmenttyp-Erkennung, Undo-Schritte pro Klick).
- **Panel** in der Sidebar (N): Kabeltyp, Durchhang-Parameter, Schlaffaktor, Normallängen, Export-Button.
- Ausbaustufe (später): einfache Darstellung der Kabel im Eevee-Viewport (dünne Wurst mit Dicke nach Typ), damit die Planung auch im Bild der Bühne lesbar bleibt.
- Kompatibilität: läuft im gleichen Modell neben BlenderDMX.

### Quellen und Ziele (vorgemerkt, Umsetzung später)

Endpunkte sollen nicht nur "irgendwelche Objektnamen" sein, sondern typisierte Anschlüsse:

- **Ziele**: BlenderDMX-Fixture-Objekte werden erkannt; snapped ein Kabelende auf ein Fixture, übernimmt die Liste den Fixture-Namen samt Patch-Information (DMX-Adresse), da BlenderDMX die Fixture-Daten im Modell hält.
- **Fixture-Leitungen**: Scheinwerfer haben eigene Kabel dran (z. B. Leonardo ca. 4–5 m – damit kommt man vom Stativ auf den Boden). Übergangslösung (M3): pro Kabel im Panel als "Fixture-Leitung (m)" abziehbar, verkürzt die Aufteilung entsprechend. Später (M4): Tabelle Fixture-Typ → Leitungslnge; wird beim Snap automatisch angesetzt und die benötigte Verlängerungslänge reduziert.
- **Quellen**: für Steckdosen, Dimmer, Verteiler/Distro, Lichtpult, DMX-Splitter etc. gibt es im Addon einen "Quellen"-Typ: benannte Marker-Objekte (Empties) oder getaggte Objekte im Raummodell, im Panel anlegbar (z. B. "Distro_1", "Steckdose_Buehne_Links", "DMX_Splitter_1", "Pult_Wichtig").
- **3-er Dosen** (Schuko-Verteiler, 3-fach, ca. 1 m Kabel hinten dran): in der Packliste als eigene Hardware-Position zählbar (Panel: Anzahl). Später als Verteiler-Quellen-Objekt: endet ein Lauf an einer Dose, deckt ihr festes 1-m-Kabel den letzten Meter, und die benötigte Verlängerungslänge reduziert sich entsprechend um 1 m.
- In der Kabelliste steht dann z. B.: `K-03, DMX, von DMX_Splitter_1 nach Spot_Truss_L_Mitte (Addr 12), 17,30 m`.
- Voraussetzung ist die Endpunkt-Kopplung (Roadmap M4): Kabelenden referenzieren Quellen-/Ziel-Objekte per ID-Verweis statt nur als Namensstring; verschiebt man ein Ende, bleibt die Verbindung erhalten.

## 7. Nicht-Ziele (bewusst außen vor)

- Keine Elektro-Berechnung (Stromlast, Phasen, Querschnitte) – Kabellänge und Packliste, keine Elektroplanung.
- Keine Photorealistik, keine Renderings – das ist ein Planungswerkzeug.
- Keine Traversenstatik (Braceworks-Klon), keine Patch-/Cue-Verwaltung.
- Keine Mehrbenutzer-Kollaboration – die .blend-Datei ist die Datenbasis.

## 8. Entscheidungen (geklärt am 11.12.2026)

1. **Eine Führung = eine Leitung.** Ein Kabel trägt genau einen Typ (Strom, DMX, …). Wird eine Führung für beides genutzt, werden zwei Kabel mit identischem Verlauf angelegt – im Tool explizit als "Mehrfachführung" markierbar, damit sie in der Ansicht als Bündel erscheinen und beim Ziehen gemeinsam gesetzt werden können.
2. **Begehbare Bereiche doppelt markiert**: als Flag in der Exportliste ("Kabelbrücke nötig") **und** sichtbar im 3D (Warnfarbe/Flag am betreffenden Segment). Markierung geschieht durch eine Zonen-Definition im Raummodell (einfaches Flächchen-Objekt "Verkehrszone") oder durch Segment-Flag im Edit-Modus.
3. **Kabelliste pro Produktion.** Die Produktion ist die organisatorische Einheit (Packliste, Umbau, Verantwortung). Der Raum wird als Szenen-Layout mitgeführt und kann wiederverwendet werden, aber die Kabel und die Liste leben an der Produktion. Wechselt der Raum, werden die Kabelverläufe im selben Modell neu gezogen bzw. kopiert.
4. **Erst CSV, später formatierte Packliste.** M1/M2 exportieren CSV (LibreOffice-tauglich). Die formatierte Ausgabe (HTML oder PDF-Packliste) ist M3-Bestandteil, kein Blocker.
5. **Blender-Version: 5.2.2 LTS** (vorhandene Installation, Ubuntu Studio). API-Änderungen an Curves/Geometry Nodes beim Umsetzen gegen diese Version testen.

## 9. Roadmap (Vorschlag)

*Umstellung vom 14.12.2026: M2 zurückgestellt zugunsten der Gastspiel-Features. Nächstes Gastspiel in 2–3 Monaten; bis dahin sollen Packliste und Normallängen sowie Quellen/Ziele einsatzbereit sein.*

1. **M1 – Minimalversion**: Klick-Routing im Bodenlauf + Vertikalabhang, Längenberechnung, CSV-Export. **✅ Fertig (v0.6.0)**, inkl. Bildschirmraum-Snap, Panel-Liste, Von/Nach-Erkennung.
2. **M3 (als Nächstes)**: Normallängen-Berechnung (Inventar pro Kabeltyp konfigurierbar), Packliste (Zusammenfassung pro Typ: wie viele 10m, 5m etc.), formatierte druckbare Ausgabe (HTML/PDF) zusätzlich zum CSV.
3. **M4**: Endpunkt-Kopplung an BlenderDMX-Fixtures (Ziele) und Quellen-Marker (Steckdosen, Dimmer, Verteiler, Pult, Splitter) mit ID-Verweis, Erinnerungshilfen fürs Einpacken.
4. **M2 (zurückgestellt)**: Catenary für freie Spann, Wand-/Flächenläufe, Snapping-Feinschliff – Verbesserung von Planungstiefe und Optik, kein Blocker für den Gastspiel-Einsatz.
5. **M5 – Verlegeplan**: übersichtlicher 2D-Plot für die Aufbauhelfer (siehe Abschnitt 10), als SVG: pro Kabeltyp und Variante (A Schaltplan / B Grundriss) ein Blatt, Kabelverläufe als Draufsicht, Beschriftungskästchen mit automatischem, überlappungsfreiem Label-Placement, druckbar. **✅ Kern gebaut (v0.8.0)**.

*Stand: 14.12.2026 – M1 fertig, M3-Kern gebaut (Packliste/Normallängen), M4 als Nächstes.*

## 10. Verlegeplan (2D-Plots für die Aufbauhelfer)

Am Ende muss ein übersichtlicher Plan für die Aufbauhelfer rauskommen – Tabellen allein reichen nicht. Zwei Ausgabevarianten aus denselben Daten, beide als SVG (pure Python-String-Bauerei wie die HTML-Packliste, keine externe Bibliothek; Druck über Browser/Inkscape → PDF):

**Variante A – Schaltplan (harte Abstraktion):**
- Raum als schlichter Umriss, Bühne/Traversen/Fixtures als blasse Symbole.
- Kabelverläufe **orthogonalisiert** (nur horizontale/vertikale Segmente, wie im Schaltplan): maximale Lesbarkeit, "hier lang, dann links".

**Variante B – Grundriss-Plan (abstrakt, aber raumtreu):**
- Raumumriss aus der echten Geometrie (projizierte Silhouette des Boden-/Raum-Objekts; Fallback: Bounding-Box), Bühne/Traverse/Fixtures an ihren realen Positionen.
- Kabelverläufe als **wahre X/Y-Projektion** der Wegpunkte (leicht geglättet): der Helfer erkennt die Lage im Raum wieder, "das Kabel läuft um die Empore herum".

**Gemeinsam:**
- Pro Kabeltyp ein Blatt (Strom, DMX, XLR getrennt).
- Farben wie im 3D (Strom rot, DMX blau, XLR grün); alles außer den Kabeln in Graustufen.
- **Beschriftungskästchen ohne Überlappung**: automatisches Label-Placement (8 Richtungen × mehrere Radien um den Kabelmittelpunkt, Kollision gegen platzierte Kästchen und Kabelverläufe, Greedy, Ausweichen nach außen; Notfall: freie Blattecke mit längerer Leader-Linie). Verbindungslinie (Leader) vom Kästchen zum Kabel.
- DIN A4/A3, Maßstabsbalken, große Schrift, Titelzeile (Produktionsname).
- Die Daten dafür liegen bereits vor (Wegpunkte, Von/Nach, Längen, Typen); der Plan ist reine 2D-Aufbereitung.

**Workflow:** Panel-Button **"Helfer-Plan (SVG)"** → schreibt pro Variante+Typ ein SVG neben die .blend (`cableroute_plan_strom_A.svg`, `_B`, …) → im Browser öffnen, Strg+P → PDF. Optionen im Panel: Variante (A/B/beide), Blattformat, Titel.
