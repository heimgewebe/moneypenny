# Moneypenny (Penny)

**Intelligente, modellübergreifende Arbeitskoordination im Heimgewebe**

Status: bestätigtes Zielbild für einen eigenständig betreibbaren Dienst; noch kein produktiver Moneypenny-Dienst.

**Verbindliche Architektur:** [Zielbild und vollständige Abnahme](docs/architecture.md).

**Executable foundation:** [Implementation and interface gaps](docs/implementation.md).

## Ziel

Ein Auftrag wird einmal in [Bureau](https://github.com/heimgewebe/bureau) registriert.
Moneypenny organisiert seine Bearbeitung bis zum nachgewiesenen Ergebnis:
priorisieren, geeignete Modelle und Agenten auswählen, Arbeit zustellen,
Übernahme verfolgen, unabhängige Reviews beauftragen, Befunde zurückgeben
und Blockaden auflösen. Der Mensch greift nur ein, wenn eine Entscheidung,
Freigabe oder fehlende Befugnis seine Beteiligung tatsächlich erfordert.

Ziel ist ein dauerhaft erreichbarer Dienst. Dot und der API-Dienst können
dieselbe Rolle übernehmen. Eine Übergabe muss den bestehenden Bureau-Auftrag
und den ursprünglichen Grabowski-Ausführungsnachweis wiederfinden.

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
Statusdatenbank, kein konkurrierender operativer Writer.

## Nachfolge und Betriebsstand

Penny ist die alleinige Nachfolgerin für die modellübergreifende Koordination von
[Regie](https://github.com/heimgewebe/regie). Regie bleibt
historische Referenz und wird nicht parallel betrieben oder wiederbelebt.
Die bestehenden technischen Funktionen für Projektauflösung, Bindung,
Zustellung und Empfang verbleiben bei ihren nativen Komponenten.

Penny priorisiert, entscheidet und beantragt Änderungen. Bureau prüft und
committet Aufgaben- und Claim-Übergänge. Grabowski führt zugelassene
Operationen als einziger operativer Writer aus. Chronik bewahrt historische
Evidenz. Eine zusätzliche Penny-Sperre, Queue oder Quittungsdatenbank ist
dafür nicht vorgesehen.

**In Entwicklung.** Dieser Architekturstand startet keinen Dienst. Bis zur
Abnahme bleiben offene Vorgänge in Bureau sichtbar und werden über Grabowski
geprüft. Die Registrierung und die lesende Koordination sind
belegt. Ein isolierter Ausführungsnachweis ist keine produktive Zustellung.
Der Produktivstatus erfordert den laufenden Dienst, nachgewiesene
Kostenbegrenzung, einmalige automatische Zustellung, Wiederaufnahme,
unabhängiges Review und die tatsächliche Abnahme des Ergebnisses in Bureau.

## Eine Rolle, mehrere Laufzeiten

Penny wird als eigenständiger, dauerhaft erreichbarer Koordinator entworfen.
Bureau bleibt die einzige Auftragswahrheit; Grabowski führt aus. Der
modellgestützte Sekretär entscheidet ereignisbezogen über Delegation,
Priorisierung, Review und Blockaden. Der Dienst funktioniert unabhängig von
einem offenen Chat.

Dot kann als interaktiver Penny dieselbe exklusive, revisionsgebundene
Koordinationszuständigkeit übernehmen. Die API-Instanz ist keine zweite
Aufgabenverwaltung und darf laufende Dot-Aufträge nicht duplizieren.
Der autonome Modelladapter wird erst nach nachgewiesener Kostensicherheit
aktiviert; kein bezahlter Fallback und keine automatischen Zusatzkosten.

Siehe [verbindliches Zielbild](docs/architecture.md) für den vollständigen
Ereignis-, Entscheidungs-, Ausführungs- und Recovery-Vertrag.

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

Die vollständige Architektur wird von Beginn an verfolgt. Der Pilot ist eine
Abnahme ihrer Verträge, keine reduzierte Zielarchitektur.

1. Vorhandene ACP-/Bureau-/Grabowski-Verträge inventarisieren und dynamische
   Konto-/Kosten-Admission vervollständigen.
2. Eigenständig startbaren Koordinator mit Modelladapter, Ereignissen, exklusiver
   Zuständigkeit, Wiederaufnahme und Tests implementieren.
3. Native Ereigniszustellung und Abgleich, Dot-Übergabe und gemeinsames
   Push-/Pull-Claim-Modell nachweisen.
4. Jeden Zugang getrennt zulassen. Ein kostenfreier, authentisierter Abo-
   oder Dot-Zugang genügt. Die API bleibt bis zum Nachweis des harten
   Inklusivbudgets gesperrt. Das sperrt keinen anderen zulässigen Weg.
5. Reale, neue und bereits bearbeitete Aufgaben bis zur echten Abnahme
   einschließlich Ausfall-, Review-, Binde- und Wiederanlauffällen validieren.
6. Betrieb, Recovery, Wirksamkeit und Kosten messen; unnötige Komplexität entfernen.

Details und Nachweise siehe [Architektur](docs/architecture.md).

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

**Leitentscheidung:** Eigenständiger, dauerhaft erreichbarer Penny-Dienst mit
Dot als gleichberechtigtem interaktivem Koordinator im selben exklusiven
Vertrag. Modellinferenz nur bei tatsächlichem Entscheidungsbedarf und
nachgewiesener Kostenfreiheit.
