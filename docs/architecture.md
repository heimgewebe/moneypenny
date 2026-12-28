# Moneypenny – verbindliches Zielbild

Status: vom Eigentümer bestätigte Architekturentscheidung, noch kein produktiver Dienst.

## Ziel

Penny koordiniert das gesamte Arbeitsaufkommen aus Bureau aktiv und verlässlich,
unabhängig von geöffneten Chats, Endgeräten, Modellwechseln und Neustarts. Ein
intelligenter Sekretär entscheidet, **was jetzt getan werden sollte, von wem,
mit welchem Kontext, und wie das Ergebnis unabhängig nachgewiesen wird**.
Der dauerhafte Betrieb darf nicht von einem Menschen abhängen, der Nachrichten
zwischen ChatGPT, Claude, Grok oder anderen Agenten weiterkopiert.

Die Lösung wird nicht auf einen kleinen Dot-Pilot als Zielarchitektur reduziert.
Ein Pilot beweist die Verträge der vollständigen Architektur, statt sie vorab
auf eine spätere Erweiterung zu verschieben. Komplexität ist vertretbar, wenn
sie einen nachweisbaren Nutzen für Zuverlässigkeit, Durchsatz, Selbstständigkeit
oder Ausfallsicherheit bringt.

## Architekturentscheidung

```mermaid
flowchart LR
  User[Eigentümer / Dot] --> B[Bureau: Aufträge, Zustände, Abnahmen]
  B --> E[Native Ereignisse und Zustandsabgleich]
  E --> P[Penny: dauerhaft erreichbarer Koordinator]
  P --> B
  P --> G[Grabowski: Admission, Routing, Zustellung, Ausführung]
  G --> A[Agenten: Codex, Claude, Grok, weitere]
  A --> G
  G --> B
  C[Chronik: Evidenz und Wissen] --> P
  P --> C
  D[Dot als interaktiver Penny] <-->|gleicher Koordinationsvertrag| P
```

Bureau bleibt die einzige fachliche Quelle für Aufträge, Prioritäten,
Abhängigkeiten, Claims und Abnahmekriterien. Grabowski bleibt der operative
Gatekeeper und einzige autoritative Writer. Chronik bewahrt relevante
Entscheidungen, Befunde und Nachweise. Penny ist die **intelligente
Koordinationsfunktion**, nicht eine neue Aufgabenverwaltung, kein zweiter
Dispatcher mit Schreibhoheit und kein zweites Langzeitgedächtnis.

Penny wird als eigenständig betreibbarer Dienst entworfen. Ein ständig
erreichbarer Dienst bedeutet nicht ständig laufende Modellinferenz:
Ereignisse, native Zustandsübergänge und Wiederaufnahme bleiben deterministisch;
das Modell wird dann gerufen, wenn Priorisierung, Diagnose, Auswahl,
Konfliktauflösung oder Bewertung tatsächlich Urteil verlangen.

## Eine Koordinations-Zuständigkeit, mehrere Laufzeiten

- Autonomer Penny: eigenständiger Dienst, der per modellgestützter Entscheidung
  und nativen Werkzeugen arbeitet. Die OpenAI API ist ein vorgesehener
  Modelladapter; ein verfügbarer anderer autorisierter Zugang kann über
  denselben Vertrag genutzt werden.
- Dot: interaktiver Koordinator im exakt gleichen Zuständigkeitsvertrag,
  mit zusätzlichem persönlichen Kontext, soweit er für die Arbeit erforderlich
  und autorisiert ist. Der Dienst übernimmt wieder, wenn Dot nicht erreichbar ist.
- Agenten: dürfen Aufgaben selbst abholen oder gezielt zugewiesen bekommen.
  Beide Wege verwenden Bureau-Claim und Grabowski-Admission, keine Konkurrenz
  um denselben Auftrag.

Bureau und Grabowski liefern bereits Aufgaben-, Run-, Claim-, Lease- und
Evidenzidentitäten. Diese werden vor der Implementierung auf eine exklusive,
revisionsgebundene Koordinationszuständigkeit geprüft und nur bei belegter Lücke
erweitert. Die Zuständigkeit ist erneuerbar, auf einen eindeutigen Eigentümer
gebunden und besitzt einen fencing token bzw. eine überprüfbare Generation.
Ein verspäteter oder abgelöster Koordinator darf keine neue Wirkung erzeugen.
Abbruch, Neustart und Übernahme müssen den bestehenden Auftrag erhalten.

## Entscheidungs- und Ausführungsvertrag

1. **Wake:** Ein kanonisches Bureau-Ereignis (neuer Auftrag, Anspruch, Status,
   Fehler, Review, Ergebnis, Änderung einer Abhängigkeit) löst eine Koordinations-
   prüfung aus. Es ist ein Hinweis, keine Autorisierung.
2. **Re-read:** Penny liest die aktuelle Aufgabe, Revision, Eingriffe,
   vorhandene Runs, Leases, PRs und Nachweisbezüge. Alte und doppelte Ereignisse
   haben keine eigenständige Wirkung. Die kanonische Identität und der letzte
   verarbeitete Stand werden über die bestehenden nativen Verträge abgeleitet.
3. **Plan:** Aktive Arbeit zuerst zu Ende bringen, neue Arbeit nach Nutzen,
   Dringlichkeit, Abhängigkeit, Fähigkeit, tatsächlichem Zugang, Aufwand und
   unabhängiger Reviewfähigkeit auswählen. Nicht neu implementieren, wenn ein
   vorhandener Stand nur noch Abnahme benötigt.
4. **Admission:** Grabowski prüft aktuelle Provider- und Kontoidentität,
   Kosten-/Quota-Grenze, Rolle und Pfad-/Repo-Lease. Das Modell schlägt nur
   vor; es kann keine Freigabe erfinden, kein zweites Konto still wechseln und
   keinen kostenpflichtigen Fallback eigenmächtig auslösen.
5. **Dispatch/Pull:** Auftrag und Kontext werden über vorhandene ACP- und
   Session-Verträge an den ausgewählten Agenten gebunden übergeben. Ein
   bestätigter Empfang ist kein Beweis der Ausführung. Versand und Rückmeldung
   sind idempotent und revisionsgebunden.
6. **Observe:** Native Status- und Heartbeat-Evidenz, tatsächliche Resultate,
   Ausführungsläufe und Reviews bestimmen die nächste Entscheidung. Bei
   Antwortverlust zuerst den ursprünglichen Lauf nachlesen, nicht neu starten.
7. **Review/repair:** Risiko bestimmt unabhängige Prüfung und Testtiefe. Ein
   Review wird an einen exakten Commit und Aufgabenvertrag gebunden. Befunde
   gehen an die ursprüngliche Ausführungsbahn zurück, wenn sie noch gültig ist.
8. **Close:** Tests, Review, Merge, Rollout, reale Nutzung und fachliche
   Abnahme bleiben getrennte Schritte. Bureau schließt nur bei erfüllten
   Kriterien. Chronik enthält die wertvollen, minimierten Erkenntnisse.
   Der Nutzer erfährt nur bedeutsame Ergebnisse, Risiken und echte Blockaden.

## Ereignis- und Recovery-Schicht

Die nachgewiesene MCP-Ereigniszustellung des ManaBrew-Weckers zeigt, dass Dot
per signiertem Webhook geweckt werden kann. Die Übertragung auf Bureau ist
eine zu prüfende Integration, **kein bereits vorhandener Dienst**. Der autonome
Dienst verwendet nach Möglichkeit denselben fachlichen Ereignisvertrag über
einen nativen Bureau-Adapter. Zustellung nach verbindlichem Commit, Replay ab
kanonischem Cursor, Deduplikation mit Ereignis-ID, Signatur/Authentifizierung,
Rückmeldung und Retry sind Bestandteil des Vertrags.

Eine verlorene Nachricht ist kein verlorener Auftrag: ein schlanker,
adaptiver deterministischer Abgleich erkennt verwaiste Zustände, abgelaufene
Claims, überholte Bearbeiter, fehlende Nachweise und abgebrochene Zustellungen.
Er nutzt Bureau als Wahrheit, nicht eine neue fachliche Queue. Technische
Zustell-/Cursor-/Lease-Metadaten gehören in den zuständigen vorhandenen
Dienst; neue Metadaten nur, wenn der konkrete Vertrag sie verlangt. Bei
unterbrochenem Betrieb startet Penny vom belegten letzten Zustand, nicht
vom vermeintlichen Gesprächsgedächtnis eines Modells.

## Modelle, Datenschutz, Sicherheit und Kosten

Der Modelladapter erhält minimalen Auftrag, autorisierte Kontextreferenzen,
aktuelle verfügbare Agenten und strukturierte zulässige Aktionen. Modelloutput
wird validiert; Ausführung ist auf erlaubte native Befehle begrenzt. Keine
beliebige Shell oder Freigabe aus einem Modellprompt. Geheimnisse bleiben im
jeweils zuständigen nativen Secret-Speicher. Aufgaben, Rohlogs und private
Chatkontexte werden nicht in dieses öffentliche Repository übernommen.

Budget ist eine operative Zulassungsbedingung, keine bloße Modellanweisung.
Der API-Adapter darf ausschließlich nachweislich verfügbares autorisiertes
Inklusivguthaben verwenden. Keine erworbenen Zusatzcredits, keine automatische
Aufladung und kein bezahlter Fallback. Unbekannte Restquote ist ein
Planungshinweis, aber ungeklärte Kostenfreiheit verhindert kostenrelevante
Ausführung. Budgetreservierung, harte Abbruchgrenze und Verbrauchsbeleg
müssen nativ abgesichert sein, bevor die API produktiv aktiviert wird. Bei
fehlender Freigabe bleiben deterministische Koordination und Dot funktionsfähig.

## Umsetzung und vollständige Abnahme

A. Bestehende technische Verträge (Bureau TaskSpec/Run, ACP, native
   Grabowski-Routen, Chronik und Provider-Gates) inventarisieren und Abweichungen
   zu diesem Zielbild aufführen. Bestehende Arbeit wiederverwenden.
B. Eigenständig startbarer Penny-Dienst mit sauber getrenntem
   Modellentscheidungsadapter, Ereignis-/Bureau-/Grabowski-Verträgen,
   exklusiver Koordinationszuständigkeit, Wiederaufnahme und Simulation.
   Keine neue fachliche Zustandsdatenbank.
C. Kanonische Ereignisse und robusten Native-Abgleich anschließen. Dot über
   einen authentifizierten Weckkanal in denselben Vertrag aufnehmen. Sowohl
   push als auch pull im gleichen Claim-Modell abnehmen.
D. Kosten- und Konto-Admission einschließlich Wechseln, abgelaufener
   Entitlement-Evidenz und tatsächlicher Erschöpfung beweisen. Erst dann
   autorisierte API-Entscheidungen produktiv initiieren.
E. Echte Fälle durchlaufen: bereits gemergter, noch als offen gekennzeichneter
   Auftrag (keine Neuimplementierung), neue Diagnose/Fix/Review/Rollout,
   fehlgeschlagene Zustellung, Agentenausfall, verspätete Antwort, Modellwechsel,
   Doppelausführung und paralleler Koordinationsversuch. Belege an die
   ursprünglichen Bureau-Aufträge zurückführen.
F. Betrieb auf einer passenden verlässlich erreichbaren Heimgewebe-Umgebung
   mit Restart/Recovery, minimalen Rechten, Gesundheitssignal und nachweisbarer
   Wiederaufnahme abnehmen. Den Betriebsort nach Erreichbarkeit, Recovery und
   Abhängigkeiten wählen, nicht voreilig an einen Desktop-Chat binden.
G. Metriken im tatsächlichen Betrieb zu Liegezeit, manueller Übergabe,
   Fehlversuchen, Doppelarbeit, Review-Funden, Kosten und belegten Abschlüssen
   auswerten. Nur nützliche Komplexität behalten.

Erfolg ist erst erreicht, wenn ein realer Auftrag ohne manuelle Copy-and-paste-
Übergabe in Bureau registriert, zuverlässig übernommen, mit den richtigen
Agenten bearbeitet, unabhängig geprüft und anhand seiner tatsächlichen
Abnahmekriterien abgeschlossen wurde. Ein zweiter Test muss belegen, dass
Penny auch nach Neustart oder Modellwechsel ohne Doppelauftrag fortsetzt.
