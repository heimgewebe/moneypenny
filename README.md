# Moneypenny (Penny)

**Intelligente, modellübergreifende Arbeitskoordination im Heimgewebe**

Status: Architektur- und Umsetzungsplan; noch kein produktiver Moneypenny-Dienst.

## Ziel

Ein Auftrag wird einmal in [Bureau](https://github.com/heimgewebe/bureau) registriert.
Moneypenny organisiert seine Bearbeitung bis zum nachgewiesenen Ergebnis:
priorisieren, geeignete Modelle und Agenten auswählen, Arbeit zustellen,
Übernahme verfolgen, unabhängige Reviews beauftragen, Befunde zurückgeben
und Blockaden auflösen. Der Mensch greift nur ein, wenn eine Entscheidung,
Freigabe oder fehlende Befugnis seine Beteiligung tatsächlich erfordert.

Moneypenny ist eine konkrete Koordinationsrolle mit optional eigenständig
betreibbarer Implementierung. Dieses Repository beherbergt die öffentliche
Spezifikation und später nur die erforderliche Koordinationslogik. Es führt
keine zweite fachliche Control Plane ein.

## Architektur und Zuständigkeiten

| Komponente | Autorität |
| --- | --- |
| Bureau | Kanonisches Aufgabenregister, Prioritäten, Abhängigkeiten, Claims, Zustände, Abnahmekriterien |
| Moneypenny | Modellgestützte Auswahl, Delegation, Nachverfolgung, Review- und Recovery-Entscheidungen |
| [Grabowski](https://github.com/heimgewebe/grabowski) | Sichere technische Zustellung und Ausführung, aktuelle Provider-Zugänge, exklusive Schreibrechte, Quoten- und Kostengrenzen |
| [Chronik](https://github.com/heimgewebe/chronik) | Dauerhaft relevante Erkenntnisse, Entscheidungen, Referenzen und Erfahrungen |
| Agenten | Fachliche Umsetzung oder unabhängige Prüfung innerhalb des zugewiesenen Auftrags und seiner Befugnisse |

Der vorhandene [ACP-Arbeitsstrang](https://github.com/heimgewebe/bureau/issues/382)
ist die Grundlage für den gemeinsamen Auftrags- und Übergabevertrag.
Er wird wiederverwendet und nur bei einer nachgewiesenen Funktionslücke erweitert.
Keine zweite Queue, kein zweiter Nachrichtenbroker, keine zweite
Statusdatenbank, kein konkurrierender operativer Writer. Die historische
[Regie-Architektur](https://github.com/heimgewebe/regie) bleibt Referenz;
Moneypenny steht für eine tatsächlich ausführbare Koordinationsfunktion,
nicht für eine neue abstrakte Plattform.

## Zwei Ausführungswege, eine Moneypenny-Rolle

### A. Dot-Penny (zuerst)

Ein autorisierter persönlicher Dot übernimmt die Koordinationsrolle,
weil er bereits relevantem Gesprächs- und Projektkontext folgen kann.
Bureau soll über vorhandene autorisierte Connector-/Ereignismechanismen
neue Aufträge, Übernahmen, Zustandsänderungen, Blockaden und Review-Ergebnisse
melden können. Der konkrete native Ereigniskanal und seine zuverlässige
Zustellung müssen im Pilot bewiesen werden.

### B. API-Penny (optional)

Eine eigenständig betreibbare Agentensitzung, z. B. mit der OpenAI Responses
API, verwendet dieselben Bureau-Aufträge, Grabowski-Verträge und
Chronik-Referenzen. Sie erhält nur den zur Aufgabe erforderlichen Kontext;
private Gespräche, persönliche Erinnerungen und Zugänge werden nicht
pauschal übernommen.

Der API-Weg wird nur aktiviert, wenn er einen belegten Erreichbarkeits-
oder Durchsatzvorteil bringt und der ausschließliche Verbrauch autorisierten
Inklusivguthabens technisch nachgewiesen ist. Keine erworbenen Zusatzcredits,
kein kostenpflichtiger Fallback, keine automatische Aufladung.
Bei erschöpftem oder ungeklärtem Guthaben stoppt der API-Weg; Bureau bleibt
funktionsfähig, Dot oder ein anderer autorisierter Koordinator kann übernehmen.

Eine gemeinsame exklusive Koordinationszuständigkeit verhindert, dass
mehrere Penny-Instanzen denselben Auftrag gleichzeitig delegieren.
Die fachliche Entscheidung ist von ihrer technischen Ausführung getrennt.
Ein modellgenerierter Vorschlag darf keine Befugnis erweitern.

## Dynamische Agentenauswahl

- Modelle, Laufzeitumgebungen, aktive Sitzungen und Fähigkeiten aus dem
  bestehenden Grabowski-Katalog und aktuellen nativen Provider-Probes lesen.
- Historische Abo-Beobachtungen sind keine dauerhaften Verfügbarkeitsurteile.
  Aktuelle Konto-/Abo-Bindung und sichere kostengrenzengebundene
  Zugänge erneut prüfen. Eine unbekannte Restquote ist ein Planungshinweis,
  kein pauschaler Grund zum Stillstand.
- Explizite Eigentümersperren, fehlende Kontobindung, tatsächliche
  Anbieterablehnungen und mögliche unautorisierte Zusatzkosten verhindern
  entsprechende Ausführungen. Keine Umgehung durch bezahlte API-Wege.
- Aufgaben nach fachlicher Eignung, realer Verfügbarkeit, Aufwand,
  Zuverlässigkeit, Review-Unabhängigkeit und Priorität verteilen.
- Agenten können Aufträge auch selbst übernehmen, sofern Bureau den Claim
  bestätigt und Grabowski die technische Ausführung autorisiert.
- Sitzungs- oder Modellwechsel erhalten den task-/run-gebundenen Kontext,
  Nachweis- und Rückgabepfad; niemals unkoordiniert einen zweiten Writer starten.

## Auftragslebenszyklus

Registriert → zugeordnet → Empfang bestätigt → in Arbeit → Review →
gegebenenfalls Korrektur → nachgewiesen abgeschlossen.

Diese Zustände sind fachliche Projektionen vorhandener Bureau-Verträge,
kein neues konkurrierendes Zustandsmodell.

Der bestehende Auftragsvertrag soll die minimal erforderlichen Angaben
transportieren: Ziel, Nicht-Ziele, Repo beziehungsweise Zielressourcen,
erlaubte Aktionen, zuständiger Run/Agent, Kontextreferenzen, Tests,
Abnahmekriterien, Fortschritts- und Stoppbedingungen. Empfang bestätigt
Zustellung, nicht Fertigstellung.

Moneypenny wird ereignisgesteuert aktiv. Deterministische Wiederaufnahme,
idempotente Zustellung, Claim/Lease, Bestätigung und bekannte
Abnahmeschritte erfolgen nativ. Nur offene Entscheidungen, neuartige
Blockaden oder Priorisierung bedürfen der Modellentscheidung.
Ereignisse werden anhand ihrer vorhandenen Identität dedupliziert; ein
verpasster Weckruf darf einen Auftrag nicht dauerhaft verwaisen lassen.

Bei ausbleibender Antwort prüft Moneypenny zunächst echten Status und
laufenden Writer, bevor sie erneut zustellt oder neu verteilt. Ungewisse
Ausführung ist kein Beweis des Scheiterns. Bei externen Blockaden wartet
sie, nimmt den Auftrag nach Wegfall wieder auf und meldet notwendige
menschliche Eingriffe ohne wiederholte unnötige Statusmeldungen.

## Review und Abnahme

Für risikoreiche Änderungen erhält ein unabhängiges Modell anderer
Anbieterfamilie den exakten Commit und die vereinbarten Prüfgrenzen.
Review-Befunde gehen an den bestehenden Bearbeiter zurück.
Risikogewichtete Tests, Review, Merge, Rollout und reale Funktionsabnahme
sind getrennte Nachweise. Bureau schließt nur bei erfüllten Kriterien.
Keine bloße Selbstauskunft, kein grüner Build als Produktionsbeweis.

## Umsetzungsplan

1. **Dynamische Zugänge.** Bereits vorhandene native Abo-/Quota-Probe und
   Gateway-Admission vervollständigen. Live-Entitlement kann eine veraltete
   Beobachtung ablösen; explizite Sperren und Kostenzaun bleiben erhalten.
   Test: zeitweilig verfügbarer Grok-Zugang wird ohne bezahlten Fallback
   korrekt erkannt, tatsächlicher Entzug bleibt gesperrt.
2. **Dot-Penny.** Ein echtes Bureau-Ereignis an den Dot ausliefern, einen
   Auftrag ohne manuelle Copy-and-paste-Übergabe zuordnen und Empfang
   unabhängig zurücklesen. Verlorene Zustellung, Doppelereignis, Neustart
   und Wiederaufnahme testen. Keinen weiteren Writer oder Scheduler bauen.
3. **Vollständiger Pilot.** Einen echten ManaBrew-/Forge-Fehlerauftrag
   durch Diagnose, Fix, unabhängiges Review, Tests und produktive Abnahme
   führen. Anschließend fünf bis zehn echte Aufträge über mehrere Modelle
   hinweg, darunter ein Ausfall und ein Reviewbefund. Bereits bestehende
   Integrationsbahnen nicht neu implementieren.
4. **API-Penny bei nachgewiesenem Bedarf.** Ereignisgesteuerter, kleiner
   Modell-Controller über den gleichen Vertrag. Native Kosten- und
   Autorisierungsgrenzen, Deduplikation, Übernahme/Handback und
   ausfallrobuste Zustände nachweisen. Nicht dauerhaft ungezielt pollen.
5. **Auswertung und Reduktion.** Manuelle Übergaben, Zustellfehler,
   Liegezeit, doppelte Arbeit, Korrekturschleifen, Reviewfunde, belegte
   Abschlüsse und Zusatzkosten messen. Nur aus realen Befunden erweitern;
   unnötige Infrastruktur entfernen.

## Abnahmekriterien und Nicht-Ziele

- Ein Auftrag wird nur einmal kanonisch in Bureau registriert; Übergabe,
  Übernahme, Ausführung und Ergebnis sind eindeutig zuordenbar.
- Kein paralleler Writer für denselben Zielbereich; keine doppelten
  Aufträge durch Wiederholung oder Rückmeldung.
- Veralteter Providerstatus verhindert keine aktuelle sichere Zulassung;
  Entzug, Kontowechsel, Kostenrisiko und tatsächliche Erschöpfung werden erkannt.
- Unabhängige Reviews und produktive Nachweise sind an den richtigen Stand gebunden.
- Echte Ausfälle werden erkannt, ohne unkontrolliert erneut zu starten.
- Null nicht autorisierte Zusatzkosten. Bei unbewiesener Kostensicherheit
  bleibt der API-Weg inaktiv.
- Private Aufgaben, Kontoinformationen, Tokens, private Dialoge, Rohlogs,
  Spielkarten und sonstige sensible Daten gehören nicht in dieses öffentliche
  Repository. Öffentliche Schemas, synthetische Fixtures und minimierte
  nicht-sensitive Nachweise sind ausreichend.

**Leitentscheidung:** Erst Dot als Penny produktiv beweisen; danach nur
den belegten Mehrwert einer eigenen API-Implementierung ergänzen.
