# Feature: passief luisteren naar de JK-BMS-masterbus

| Onderdeel | Waarde |
| --- | --- |
| Document | `feature-passive-listning.md` |
| Status | Ontwerpvoorstel; nog niet geïmplementeerd. Besluiten van 30 november 2026 verwerkt in §5, §8 en §9. |
| Datum | 29 november 2026 |
| Project | [basmeerman/jkbms2mqtt](https://github.com/basmeerman/jkbms2mqtt) |
| Onderzochte basis | Versie 2.5.2, commit `ee86265232ecf354a1a5c85664fd24fbc0f858b0` |
| Doelinstallatie | Zes JK-PB-accupacks; busadressen `0,2,3,4,5,6` |
| Regelarchitectuur | JK-master → native CAN → Cerbo GX → Victron |

## 1. Doel en uitgangspunten

Voeg een bedrijfsmodus `passive_listening` toe aan jkbms2mqtt. In deze modus ontvangt de software uitsluitend het bestaande verkeer tussen de JK-master en zijn slaves. Zij vertaalt dat verkeer naar de bestaande MQTT- en Home Assistant-entiteiten, zonder zelf opdrachten naar de BMS-bus te sturen.

De JK-master blijft verantwoordelijk voor het opvragen van de andere packs en voor de native CAN-communicatie met de Cerbo. Monitoring via jkbms2mqtt, MQTT en Home Assistant mag geen voorwaarde worden voor de werking van deze regeling.

De wijziging moet de bestaande monitoring bruikbaar houden na de adreswijziging van het oorspronkelijke fysieke pack 1 naar masteradres 0. De packs heten in Home Assistant naar hun busadres: BMS 0, 2, 3, 4, 5 en 6 (§5). Het oorspronkelijke pack 1 wordt eenmalig gemigreerd naar BMS 0, met behoud van historie (§5.1).

De ontwikkeling begint met lokale ontvangst- en replayproeven. Pas wanneer het werkelijk ontvangen verkeer, de packidentificatie en de velddekking bekend zijn, wordt de productiecode aangepast.

### 1.1 Vaststaande context

- De installatie bevat zes 16S-packs met een nominale celcapaciteit van 314 Ah.
- Het oorspronkelijke fysieke pack 1 vervult de masterrol en heeft nu busadres 0.
- De andere packs hebben de adressen 2, 3, 4, 5 en 6.
- De JK-master levert via CAN de accugegevens en limieten aan de Cerbo.
- Het eerder gebruikte gatewayendpoint is `192.168.8.153:502`. Of deze gateway het native master/slaveverkeer ongevraagd en transparant doorgeeft, moet nog met een ontvangstproef worden vastgesteld.
- In de onderzochte projectdocumentatie is een JK_PB2A16S20P met hardware 15A en firmware 15.41 beschreven. Dat bewijst niet dat alle zes packs dezelfde versie hebben of dat iedere firmwarevariant hetzelfde protocol gebruikt.

### 1.2 Buiten de eerste implementatie

Dit voorstel omvat geen wijziging van BMS-beveiligingswaarden, laad- of ontlaadlimieten, celkalibratie, ESS-instellingen of CAN-aansturing. Het omvat ook geen automatische masterovername, actieve aanvulling van ontbrekende gegevens of nieuwe regeling vanuit Home Assistant.

De bestaande actieve modus blijft beschikbaar voor installaties waarin jkbms2mqtt zelf de toegestane pollingmaster is. De passieve modus krijgt een afzonderlijk ontvangstpad.

## 2. Onderzoek en bruikbare voorbeelden

De onderstaande projecten zijn beoordeeld vanuit de verwijzingen in de eigen documentatie, aangevuld met een protocolanalyse. Het onderscheid tussen actief opvragen en werkelijk passief ontvangen bepaalt welke onderdelen bruikbaar zijn.

| Project | Relevante bevinding | Toepassing in dit ontwerp |
| --- | --- | --- |
| [phinix-org/Multiple-JK-BMS-by-Modbus-RS485][phinix] | De integratie vraagt gegevens actief op; de documentatie bevat ook captures van native master/slaveverkeer op UART2. | Referentie voor de cyclus van mastergegevens, slavevragen en antwoorden. |
| [ciciban/jkbms-PB2A16S20P][ciciban] | Gebruikt actieve Modbus FC03-lezingen en documenteert velden en registerbetekenissen. | Referentie voor schaalfactoren en veldbetekenissen; geen passief transport overnemen. |
| [syssi/esphome-jk-bms][syssi-pb] | Het PB-Modbusvoorbeeld gebruikt actieve polling. De repository bevat daarnaast andere JK-protocollen. | Alleen relevante PB-velden vergelijken; de oudere `4E57`-parser is geen vervanging voor een PB-masterbusdecoder. |
| [jean-luc1203/jkbms-rs485-addon][jeanluc] | Ondersteunt native broadcastontvangst en een TCP-gateway, met onder meer `bms_broadcasting`. | Het meest vergelijkbare gebruiksmodel voor luisteren naar bestaand busverkeer. |
| [basmeerman/jkbms-rs485-addon-dashboards][old-dashboard] | Bevat het eerdere dashboard- en master/broadcastontwerp. | Referentie voor presentatie en migratie; de betekenis van `BMS_master` opnieuw toetsen. |
| [mr-manuel/venus-os_dbus-serialbattery][protocol-study] | Beschrijft native JK-PB-verkeer, inclusief vragen, payloads en aanvullende bevestigingen. | Aanvullende referentie voor framing en packtoewijzing; de actieve driver niet als passieve regeling overnemen. |

### 2.1 Een sniffer kan toch zenden

De onderzochte snifferuitwerking rond [syssi pull request 464][syssi-pr] en de [txubelaxu-fork][sniffer-code] bevat ook zendgedrag, bijvoorbeeld voor ontbrekende informatie of masterfunctionaliteit. De naam “sniffer” is daarom onvoldoende bewijs dat software uitsluitend luistert.

Voor deze feature is nul uitgaand BMS-verkeer een vaste eigenschap van de modus. De software mag geen ontbrekende gegevens ophalen, ook niet incidenteel of na een stille periode.

### 2.2 Masterpack en accubank zijn verschillende gegevensbronnen

`BMS_master` is op zichzelf een aanduiding van een rol of adres. Het is geen bewijs dat alle velden banktotalen bevatten. Native verkeer kan de eigen packgegevens van master 0 bevatten, gevolgd door verkeer voor de slaves. De aggregatie die de JK-master naar CAN verstuurt, hoeft niet in dezelfde vorm op RS485 te verschijnen. [Bronnen: phinix][phinix] en [protocolanalyse][protocol-study].

Het datamodel onderscheidt daarom:

1. **Fysiek masterpack:** BMS 0 (het oorspronkelijke pack 1), met busadres 0.
2. **Fysieke slavepacks:** BMS 2 tot en met BMS 6.
3. **Afgeleide bankgegevens:** door de software berekend uit de individuele packs.
4. **Werkelijk ontvangen bankgegevens:** alleen gebruiken als de capture aantoont dat een veld een bankwaarde is.

Een ontvangen masterpackwaarde mag nooit stilzwijgend als bankwaarde worden gepubliceerd.

## 3. Gewenste architectuur

```mermaid
flowchart TD
    M["JK-master 0 — fysiek pack 1"]
    S["JK-slaves 2 t/m 6"]
    B["Bestaande RS485-bus"]
    C["Cerbo en Victron-regeling"]
    G["Transparante TCP-gateway"]
    J["jkbms2mqtt — passief ontvangen"]
    H["MQTT en Home Assistant"]

    M <-->|"Masterverkeer"| B
    S <-->|"Antwoorden"| B
    M -->|"CAN: bankgegevens en limieten"| C
    B -->|"Bestaand verkeer meelezen"| G
    G -->|"Ontvangen bytes"| J
    J -->|"Packgegevens en diagnostiek"| H
```

| Component | Verantwoordelijkheid |
| --- | --- |
| JK-master 0 | Native master/slavecommunicatie en CAN-rapportage aan de Cerbo. |
| JK-slaves | Eigen packbeveiliging en antwoorden volgens het native protocol. |
| Gateway | Ontvangen busbytes transparant beschikbaar maken, zonder eigen polling of seriële heartbeat. |
| jkbms2mqtt | Ontvangen, valideren, toewijzen, normaliseren en publiceren. |
| Home Assistant | Weergave, historie, afgeleide monitoring en meldingen. |

Stoppen of herstarten van jkbms2mqtt mag de native JK/Cerbo-regeling niet onderbreken. De feitelijke elektrische eigenschappen van de gateway moeten tijdens de proef afzonderlijk worden gecontroleerd; een softwarematige ontvangstmodus bewijst niet automatisch dat de aangesloten hardware de bus ongemoeid laat.

## 4. Bedrijfsmodi en verbod op zenden

| Onderdeel | `active_polling` | `passive_listening` |
| --- | --- | --- |
| Gegevens verzamelen | Zelf registers opvragen. | Bestaand native verkeer ontvangen. |
| Pollinglus | Bestaande actieve werking. | Niet starten. |
| BMS-writes | Volgens bestaande schrijfrechten. | Altijd geweigerd. |
| Ontbrekende velden | Actief opvragen waar ondersteund. | Als onbekend of ontbrekend weergeven. |
| Stille bus | Actieve verbindingslogica volgens bestaande modus. | Diagnose tonen; geen verzoek sturen. |
| Herverbinding | Bestaand gedrag. | Ontvangst herstellen, zonder BMS-probe. |

De onderzochte versie 2.5.2 ondersteunt de voorgestelde passieve modus nog niet; ook de huidige adresvalidatie moet worden uitgebreid voor adres 0. Zie [configuratieschema][own-config] en [configuratiecode][own-config-code].

### 4.1 Verplichte eigenschappen

- Geen scans, startqueries, firmwarequeries, readbacks, retries van BMS-verzoeken, kalibratiecommando's of writes.
- Geen automatische overgang naar een actieve modus bij stilte of onvolledige data.
- Geen masterovername.
- De bestaande actieve pollinglus en `WriteExecutor` krijgen in deze modus geen toegang tot de bus.
- Een MQTT-commando dat toch binnenkomt, wordt expliciet afgewezen.
- Een configuratie met `passive_listening` en ingeschakelde schrijfrechten is ongeldig en krijgt een duidelijke foutmelding.
- Er komt geen afzonderlijke `allow_transmit`-optie waarmee de betekenis van passief luisteren kan worden veranderd.

TCP verbinden, opnieuw verbinden en normale TCP-bevestigingen zijn toegestaan. De eis betreft **nul uitgaande BMS-applicatiebytes richting de seriële bus**. MQTT-publicaties behoren tot de monitoring en blijven toegestaan.

Poort 502 bewijst niet dat een gateway ongevraagd RS485-verkeer doorstuurt. Een gateway die alleen antwoorden op zelf ontvangen Modbus-TCP-verzoeken terugstuurt, voldoet niet zonder een passende transparante bedrijfsmodus.

## 5. Packidentiteit is het busadres

**Besluit 30 november 2026:** de packidentiteit is het busadres. Er komt geen afzonderlijke mapping tussen adres en packnummer; de eerder voorgestelde `bms_identity_map` vervalt.

Een pack op busadres `x` krijgt:

| Onderdeel | Patroon | Voorbeeld adres 0 |
| --- | --- | --- |
| Devicenaam | `<bms_name_prefix> x` | `BMS 0` |
| Home Assistant-entiteit | `<domein>.bms_x_<object_id>` | `sensor.bms_0_total_voltage` |
| MQTT-topic | `BMS_x/<veld>` | `BMS_0/Total_Voltage_V` |
| Device identifier | `BMS_x_device` | `BMS_0_device` |
| Entity-unique-ID | `BMS_x_device_<object_id>` | `BMS_0_device_total_voltage` |

Dit is het bestaande patroon van versie 2.5.2; alleen adres 0 wordt nieuw toegestaan. Naam en adres komen zo overeen met de JK-app en de JK-master.

| Busadres | Device | Rol | Fysiek pack |
| --- | --- | --- | --- |
| 0 | BMS 0 | Master | Het oorspronkelijke BMS 1 |
| 2 | BMS 2 | Slave | Ongewijzigd |
| 3 | BMS 3 | Slave | Ongewijzigd |
| 4 | BMS 4 | Slave | Ongewijzigd |
| 5 | BMS 5 | Slave | Ongewijzigd |
| 6 | BMS 6 | Slave | Ongewijzigd |

Gevolg: bij een toekomstige adreswijziging krijgt een pack een nieuwe identiteit. Dat is een bewuste keuze voor eenvoud; zo'n wijziging vraagt opnieuw een eenmalige migratie zoals in §5.1. De masterrol is een diagnostisch attribuut, geen onderdeel van de naam.

### 5.1 Eenmalige migratie BMS 1 → BMS 0

Alleen het oorspronkelijke pack 1 verandert van identiteit. Een eenmalig script `scripts/migrate_bms_1_to_0.py`, opgezet zoals het bestaande `scripts/rename_entities.py`, behoudt de historie.

Voorgestelde volgorde:

1. **Inventaris.** Een dump van de entity registry (device `BMS_1_device`) vastleggen. Het script toont in een dry-run per entiteit `bms_1_<id>` → `bms_0_<id>` en stopt bij elk doel-ID dat al bestaat. Entiteit-ID's komen uit de dump, niet uit logs of afgeleide slugregels.
2. **Add-on gestopt** houden tijdens de migratie.
3. **Hernoemen in de registry.** Iedere `bms_1_*`-entiteit krijgt het entiteit-ID `bms_0_*`. Home Assistant neemt bij een hernoeming de recorderhistorie en langetermijnstatistiek mee.
4. **Oude discovery verwijderen.** Lege retained configberichten voor `BMS_1` publiceren, zodat de oude registry-entries verdwijnen. De recorderdata blijft onder `bms_0_*` staan.
5. **Add-on starten** met adres 0. De nieuwe entiteiten (unique-ID `BMS_0_device_*`) krijgen de vrijgekomen ID's `bms_0_*` en sluiten aan op de bestaande historie.
6. **Pas daarna** een ruimte (area) aan `BMS 0` toewijzen. Een nieuw aangemaakte entiteit in een device met een ruimte krijgt anders een ruimteprefix in het ID (#29).

**Te verifiëren vóór gebruik:** dat historie en statistiek na stap 3–5 werkelijk aansluiten. Eerst testen met één entiteit en het resultaat in de geschiedenisgrafiek controleren.

Handgemaakte dashboardkaarten en automatiseringen met `bms_1` moeten worden aangepast; het script somt de gevonden verwijzingen op maar wijzigt ze niet. Het automatisch gegenereerde dashboard volgt vanzelf.

Packs 2–6 hebben geen migratie nodig.

### 5.2 Automatische detectie van packs (`bms_ids: auto`)

De standaardwaarde wordt `auto`. Een expliciete lijst, zoals `"0,2,3,4,5,6"`, blijft mogelijk als allowlist.

**Passieve modus** (zendt niets):

- Een adres wordt een pack na een geldig frame (checksum klopt en een ACK met dat adres volgt) in minstens twee cycli. Eén los frame maakt geen device aan.
- Toewijzing gebeurt op het ACK-adres, niet op de laatst gestelde vraag. De capture van 30 november toont dat de eigen frames van master 0 direct volgen op een probe naar adres 15; toewijzen op de laatste vraag zou ze aan adres 15 geven.
- Een pack dat verdwijnt wordt na `stale_after_s` onbeschikbaar. **Implementatie 2.6.0 (na review):** een onthouden pack (`auto`) dat een uur zwijgt, wordt vergeten: uit `/data/known_packs.json`, het dashboard en de banktotalen, zodat een verwijderd pack de banktotalen niet blijvend onbeschikbaar houdt. Gehoord, keert het vanzelf terug. Een pack in `bms_ids` wordt nooit vergeten. Bij een start zijn alle verwachte packs eerst onbeschikbaar tot hun eerste frame.
- Met een expliciete lijst worden frames van andere adressen genegeerd en eenmalig gelogd.

**Actieve modus:**

- Bij de start worden adressen 1–15 eenmalig afgetast met een korte time-out (0,5 s, zonder retries). **Implementatie 2.6.0:** geen periodieke herscan; een herscan zou de pollinglus seconden blokkeren. Antwoordt geen enkel adres, dan wordt elke 30 s opnieuw gescand. Een pack dat de scan mist, verschijnt bij de volgende start; voor een bank die altijd volledig moet zijn, staat de lijst in `bms_ids`. Met `auto` slaat actieve modus het opruimen van verweesde discovery over: één scan bewijst niet dat een pack weg is.
- **Adres 0 wordt in actieve modus nooit bevraagd.** In Modbus RTU is 0 het broadcastadres: geen pack antwoordt, en een schrijfopdracht naar 0 bereikt alle packs tegelijk. Een expliciete `0` in `bms_ids` bij actieve modus wordt geweigerd.

Validatie: geldige adressen zijn 0–15 in passieve modus en 1–15 in actieve modus; dubbele adressen worden geweigerd.

## 6. Ontvangst, framing en velddekking

### 6.1 Van bytestroom naar gevalideerde frames

Een TCP-ontvangstblok is geen protocolframe. De ontvanger moet over meerdere ontvangstblokken bufferen en meerdere frames uit één ontvangstblok kunnen halen.

De parser moet omgaan met:

- Een frame dat over meerdere TCP-blokken is verdeeld.
- Meerdere frames die samen binnenkomen.
- Ruis, een ongeldige checksum en een afgebroken frame.
- Onbekende frametypes of firmwarevarianten.
- Een verbroken verbinding tijdens een frame of request/responsecyclus.

Na opnieuw verbinden worden onvolledige buffers en nog openstaande toewijzingscontext verwijderd. Een oud fragment mag niet met een nieuwe cyclus worden gecombineerd.

Een waarde wordt pas geaccepteerd na controle van de frame-integriteit én een betrouwbare packtoewijzing. Toewijzing kan afhankelijk zijn van een voorafgaande vraag, identificatie in een payload of een aanvullende bevestiging; de precieze regels volgen uit de gevalideerde capture. Ambigue data wordt niet standaard aan adres 0 toegewezen.

De bronnen beschrijven onder meer frames met header `55 AA EB 90`, maar verschillen in framevarianten, lengte en veldoffsets. Die informatie is een onderzoekshulp, geen reden om zonder verificatie één vaste layout te implementeren. Zie [phinix][phinix], [sniffercode][sniffer-code] en [protocolanalyse][protocol-study].

### 6.2 Afzonderlijke decoder, gedeeld intern model

De nieuwe native-busdecoder staat naast de bestaande actieve Modbusdecoder. Beide leveren gegevens aan een gedeeld model voor fysieke packs. MQTT- en discoverycode kunnen zo worden hergebruikt zonder te doen alsof native frames gewone antwoorden op eigen Modbusqueries zijn.

| Gegevensgroep | Voorbeelden | Actualiteit en gedrag |
| --- | --- | --- |
| Livegegevens | Pack- en celspanningen, stroom, vermogen, SoC, temperaturen, status. | Eigen tijdstip van laatste geldige ontvangst. |
| Instellingen | Spanningsdrempels, stroombeveiligingen, balansinstellingen. | Eigen tijdstip; een liveframe maakt instellingen niet opnieuw actueel. |
| Apparaatinformatie | Model, firmware, serienummer. | Alleen publiceren als werkelijk ontvangen of herkenbaar als eerder opgeslagen informatie. |
| Afgeleid | Berekend vermogen of bankwaarden. | Herkomst en gebruikte packs expliciet. |
| Niet ontvangen | Niet uitgezonden of nog niet geïdentificeerde velden. | Onbekend; nooit opvullen met nul. |

Livegegevens en instellingen kunnen beschikbaar zijn terwijl bijvoorbeeld type-03-apparaatinformatie ontbreekt. Dat is geen aanleiding om actief extra gegevens op te halen.

De bestaande eenheden, schaalfactoren en tekenconventie blijven behouden, waaronder negatieve stroom voor ontladen. De daadwerkelijke conversie uit het native formaat wordt met appwaarden en captures gecontroleerd. Kalibratiewaarden worden niet automatisch gewijzigd.

Laad- en ontlaadbeveiligingsdrempels zijn geen vervanging voor de actuele CAN-limieten CCL, DCL en CVL. Die limieten mogen niet worden verzonnen door beveiligingsinstellingen van packs op te tellen.

## 7. Actualiteit, beschikbaarheid en bankgegevens

### 7.1 Per pack en per gegevensgroep

Een actieve TCP-verbinding betekent niet dat alle packs actuele data leveren. Verkeer voor één pack mag de actualiteit van een ander pack niet verversen.

Leg minimaal vast:

- Tijdstip van de laatste geldige livegegevens per pack.
- Tijdstip van de laatste ontvangen instellingen per pack.
- Leeftijd en beschikbaarheid van de gegevens.
- Aantal verwachte, waargenomen en actuele packs.
- Tellers voor ongeldige en niet toewijsbare frames.
- Verbindingsstatus en ontvangen bytes; een diagnostische teller voor uitgaande BMS-bytes moet nul blijven.

Maak onderscheid tussen verbinding verbroken, wachten op eerste geldige data, actuele gegevens, verouderde gegevens en gedeeltelijke velddekking. Een pack kan actuele livegegevens hebben terwijl bepaalde instellingen nog onbekend zijn.

Gebruik voor Home Assistant zo nodig afzonderlijke beschikbaarheid van de bridge en van het pack. Bij meerdere availability-topics kan `availability_mode: all` beide voorwaarden combineren. Retained MQTT-data of een herstart mag oude waarden niet opnieuw actueel laten lijken. De [Home Assistant-documentatie][ha-mqtt] waarschuwt specifiek voor de combinatie van retained statusberichten en `expire_after`.

### 7.2 Bankgegevens in de eerste versie

Behoud voorlopig de bestaande Home Assistant-banktemplates en hun entiteitsidentiteiten. Verbeter daarin de controle op actualiteit en volledigheid. Introduceer niet tegelijkertijd een onnodige migratie naar nieuwe banktopics. De huidige templates staan in [jkbms_aggregates.yaml][own-aggregates].

| Bankgegeven | Gewenste betekenis |
| --- | --- |
| Totale stroom | Som van de actuele stroommetingen van de vereiste fysieke packs. |
| Totaal vermogen | Som van de gevalideerde packvermogens of van `V × I` per pack. |
| Bankspanning | Een duidelijk benoemde representatieve of afgeleide spanning; parallelle packspanningen nooit optellen. |
| Minimale/maximale celspanning | Uiterste waarde met pack- en celidentificatie. |
| SoC | De bestaande betekenis behouden; een minimum-SoC niet ongemerkt vervangen door een gemiddelde. |
| Temperatuur | Cel-/packtemperatuur en MOS-temperatuur afzonderlijk benoemen. |
| Volledigheid | Zes van zes vereiste packs actueel, plus inzicht in de maximale leeftijd van de gebruikte metingen. |

De standaard is `strict`: een banktotaal waarvoor alle packs nodig zijn wordt onbekend of niet beschikbaar wanneer een vereist pack ontbreekt. Een optionele `partial`-weergave moet het resultaat duidelijk als gedeeltelijk markeren en vermelden welke packs zijn gebruikt.

Alarmen vragen een afzonderlijke regel:

- Een actueel waargenomen alarm blijft **waar**, ook wanneer een ander pack ontbreekt.
- De bankalarmsensor is alleen **onwaar** als alle vereiste alarmgegevens actueel en beschikbaar zijn en geen van de packs een alarm meldt.
- Zonder waargenomen alarm en met ontbrekende informatie is de bankalarmstatus **onbekend**.

De packs worden niet exact gelijktijdig uitgelezen. Gebruik daarom een volledige mastercyclus of een gecontroleerd tijdvenster en publiceer de maximale leeftijd. De definitieve tijdgrenzen volgen uit de capture.

Communicatie met een pack bewijst niet dat zijn breaker gesloten is. De software mag op basis van aanwezigheid alleen geen elektrisch beschikbare capaciteit, laadruimte of ontlaadvermogen bevestigen. De nominale bankcapaciteit is evenmin automatisch de op dat moment aangesloten capaciteit.

Een toekomstige bron `BMS_bank` kan uitsluitend worden toegevoegd wanneer werkelijk ontvangen bankvelden zijn aangetoond. Die gegevens blijven gescheiden van de fysieke waarden van `BMS_0`.

## 8. Configuratievoorstel

**De opties en het YAML-voorbeeld hieronder zijn een ontwerp. Versie 2.5.2 ondersteunt ze nog niet.**

### 8.1 Gegroepeerde opties met leesbare labels

**Besluit 30 november 2026:** de opties worden in groepen ingedeeld en krijgen leesbare labels en beschrijvingen.

De add-onconfiguratie ondersteunt geneste dictionaries tot een diepte van twee. Een vertaalbestand `translations/en.yaml` geeft iedere optie een `name` en `description`; geneste opties krijgen die via `fields:`. Bron: [add-onconfiguratie, "Options / Schema" en "App translations"][ha-app-config]. Of de UI groepen als inklapbare secties toont, staat niet in die bron en wordt bij de eerste installatie gecontroleerd.

| Groep (sleutel) | Label | Optie | Label | Geldt voor |
| --- | --- | --- | --- | --- |
| `connection` | Connection | `transport` | Transport | beide |
| | | `gateway_host` | Gateway host | beide, bij TCP |
| | | `gateway_port` | Gateway port | beide, bij TCP |
| | | `serial_device` | Serial device | beide, bij USB (was `jkbms_path`) |
| `bus` | BMS bus | `topology` | Operating mode | beide |
| | | `bms_ids` | BMS addresses | beide; `auto` of lijst |
| | | `bms_name_prefix` | Device name prefix | beide |
| `active_polling` | Active polling | `poll_interval_s` | Poll interval (s) | alleen actief |
| | | `min_frame_gap_ms` | Minimum frame gap (ms) | alleen actief |
| | | `enable_basic_writes` | Allow basic setting writes | alleen actief |
| | | `enable_safety_writes` | Allow safety setting writes | alleen actief |
| `passive_listening` | Passive listening | `stale_after_s` | Mark pack unavailable after (s) | alleen passief |
| `mqtt` | MQTT | `host`, `port`, `user`, `password` | Broker host / port / user / password | beide (was `mqtt_*`) |
| | | `discovery_prefix` | Discovery prefix | beide |
| | | `ha_status_topic` | Home Assistant status topic | beide |
| `home_assistant` | Home Assistant | `install_dashboard` | Install dashboard | beide |
| | | `dashboard_cells` | Cells per pack on dashboard | beide |
| | | `clean_orphaned_discovery` | Remove orphaned entities | beide |
| | | `bank_completeness` | Bank totals when a pack is missing | beide |
| `diagnostics` | Diagnostics | `log_level` | Log level | beide |
| | | `debug_unverified_fields` | Publish unverified fields | beide |
| | | `recording_enabled` | Record transactions | beide |

Iedere beschrijving vermeldt de modus waarin de optie werkt, bijvoorbeeld: *"Only used in Active polling mode. Ignored in Passive listening."*

Een add-onschema kan velden niet verbergen op basis van een andere optie. Opties voor de niet-gekozen modus blijven daarom zichtbaar en worden bij de start genegeerd, met één logregel.

Keuzelijsten (`list(...)`) tonen de ruwe waarde; vertalingen bestaan alleen per optie. **Besluit 30 november 2026:** de waarden van `topology` worden daarom zelf leesbaar: `active_polling` en `passive_listening`. De beschrijving vult aan: *"active_polling = this add-on polls the packs and may write settings; passive_listening = listen to an existing JK master, never transmit."*

### 8.2 Startcontroles

| Situatie | Gedrag |
| --- | --- |
| `passive_listening` en `enable_basic_writes` of `enable_safety_writes` aan | **Start geweigerd** met een duidelijke fout (§4.1). |
| `active_polling` met adres 0 in `bms_ids` | Start geweigerd: adres 0 is Modbus-broadcast (§5.2). |
| Opties van de andere modus ingesteld | Genegeerd; één logregel. |
| Dubbele of ongeldige adressen | Start geweigerd. |

### 8.3 Migratie van platte naar gegroepeerde opties

Bestaande installaties hebben platte opties zoals `gateway_host` en `mqtt_host`.

**Bevinding bij de implementatie:** Supervisor schrijft `/data/options.json` uit de *tegen het nieuwe schema gevalideerde* opties en laat onbekende sleutels weg (Supervisor `apps/options.py`, `AppOptions.__call__`; `apps/app.py`, `write_options`; commit `3c77d367`). Na de upgrade staan in dat bestand dus alleen de nieuwe groepen met standaardwaarden; de eigen waarden van de gebruiker ontbreken daar.

De add-on migreert daarom bij de eerste start, vóór de configuratie wordt gelezen:

1. `GET /addons/self/info` levert de opgeslagen opties inclusief de oude platte sleutels (Supervisor `api/apps.py`, `info_data`).
2. De platte waarden worden naar hun groep verplaatst; `master_poll` wordt `active_polling`.
3. Het resultaat wordt opgeslagen met `POST /addons/self/options`, zoals bashio `bashio::app.options` doet (bashio `lib/apps.sh`, commit `77665f10`). `hassio_api: true` is al ingesteld.
4. Deze eerste start gebruikt direct de gemigreerde opties. Mislukt het opslaan, dan draait de add-on toch met de juiste waarden en vraagt de log om de configuratie één keer op te slaan.
5. Kan de Supervisor na vijf pogingen (ca. 15 s) niet worden gelezen en bevat `/data/options.json` precies de standaardwaarden, dan weigert de add-on te starten: anders zou een geüpgradede installatie zonder melding met de standaardgateway en -broker draaien.

`topology: active_polling` is de standaard; een gemigreerde installatie verandert niet stilzwijgend van modus.

### 8.4 Opties voor een latere uitbreiding

| Optie | Alleen toevoegen wanneer |
| --- | --- |
| `bank_source: derived / observed / none` | Er daadwerkelijk meerdere ondersteunde bankbronnen zijn; `observed` vereist aangetoonde bankpayloads. |
| Expliciet decoderprofiel | Meerdere gevalideerde firmware-/protocolvarianten dat nodig maken. |
| Raw-capture in de add-on | De lokale Mac-proef is afgerond en opslaglimieten, rotatie en bewaartermijn zijn uitgewerkt. |
| Aanvullende bron voor metadata | Herkomst en actualiteit expliciet zijn; nooit via automatische polling op de gedeelde bus. |

Instellingen uit andere projecten, zoals `bms_broadcasting`, `use_gateway` of `gateway_ip_port`, zijn referenties voor gedrag. Ze zijn geen geldige jkbms2mqtt-opties. Zie de [Jean-Luc-configuratie][jeanluc-config].

### 8.5 Voorbeeld voor deze installatie

```yaml
connection:
  transport: tcp_gateway
  gateway_host: 192.168.8.153
  gateway_port: 502
  serial_device: /dev/ttyUSB0

bus:
  topology: passive_listening
  bms_ids: auto          # of "0,2,3,4,5,6" als allowlist
  bms_name_prefix: BMS

active_polling:          # genegeerd in passive_listening
  poll_interval_s: 5.0
  min_frame_gap_ms: 50
  enable_basic_writes: false
  enable_safety_writes: false

passive_listening:
  stale_after_s: 15      # 3 gemeten cycli van ca. 4,84 s

mqtt:
  host: core-mosquitto.local.hass.io
  port: 1883
  user: ""
  password: ""
  discovery_prefix: homeassistant
  ha_status_topic: homeassistant/status

home_assistant:
  install_dashboard: true
  dashboard_cells: 16
  clean_orphaned_discovery: false
  bank_completeness: strict

diagnostics:
  log_level: info
  debug_unverified_fields: false
  recording_enabled: false
```

`stale_after_s: 15` is afgeleid uit de capture van 30 november 2026: 123 cycli, mediaan 4,84 s, maximum 4,94 s. Iedere pack wordt elke cyclus gelezen.

## 9. MQTT en Home Assistant

### 9.1 Bestaande gebruikersinterface behouden

Behoud topics, device identifiers, entity-unique-ID's, eenheden, stroomrichting en de betekenis van bestaande sensoren. Alleen pack 1 → 0 verandert, via de migratie in §5.1.

Voeg alleen noodzakelijke diagnostiek toe: busadres, rol, data-ouderdom, verbindingsstatus, volledigheid en parserfouten. Ontbrekende data wordt niet vervangen door een schijnbaar geldige nulwaarde.

### 9.2 Schrijfbare instellingen in passieve modus

**Besluit 30 november 2026:** controls blijven altijd geregistreerd en zijn onbeschikbaar wanneer schrijven niet mag. Dit is het model van versie 2.5.0 en later (#31), nu ook voor passieve modus.

| Benadering | Oordeel |
| --- | --- |
| Control altijd geregistreerd, `unavailable` als schrijven niet mag | **Gekozen.** Zichtbaar en grijs; de alleen-lezen tweelingsensor toont de waarde. Entiteit-ID's blijven stabiel. |
| Control alleen aanmaken als schrijven mag | Afgewezen: entiteiten verschijnen en verdwijnen, met het ruimteprefixprobleem van #29. |
| Altijd bedienbaar, fout pas bij schrijven | Afgewezen: de gebruiker ziet pas na een klik dat het niet kan. |

Uitwerking in passieve modus:

- **Schrijfniveaus geforceerd uit.** De retained topics van beide schrijfniveaus worden `OFF`, ongeacht de configuratie. Alle controls worden daardoor onbeschikbaar. `binary_sensor.jkbms2mqtt_basic_writes` en `binary_sensor.jkbms2mqtt_safety_writes` tonen `off`.
- **Nieuwe modussensor.** `sensor.jkbms2mqtt_mode` op het bridge-device, met de waarde `active_polling` of `passive_listening`. Een dashboard kan daarmee uitleggen waarom controls grijs zijn.
- **Beschikbaarheid per pack.** Iedere entiteit van een pack (behalve `Last seen`) volgt naast de bridge-LWT ook `BMS_x/availability`. Passieve modus zet die op `offline` na `stale_after_s` zonder geldig frame; actieve modus houdt hem `online`, zoals het gedrag vóór 2.6.0.
- **Weigering in de backend.** Een MQTT-commando dat toch binnenkomt wordt geweigerd en gelogd; er gaat niets naar de bus. Alleen een control in de UI uitschakelen is onvoldoende. In passieve modus krijgen de pollinglus en de `WriteExecutor` geen toegang tot de bus.
- **Configuratie met schrijfrechten wordt geweigerd** (§8.2).

Voorbeeld van een afwijzing:

> Wijziging afgewezen: deze instantie gebruikt passive_listening en verstuurt geen BMS-opdrachten.

### 9.3 Herstart en migratie

Bij een herstart van Home Assistant of MQTT mag discovery opnieuw worden gepubliceerd. De oorspronkelijke ontvangsttijd van meetdata blijft daarbij bepalend voor beschikbaarheid.

`clean_orphaned_discovery` blijft uit tot de migratie van §5.1 is afgerond. Daarna mag het de achtergebleven `BMS_1`-discovery opruimen.

### 9.4 Dashboard opnieuw opbouwen

**Besluit 30 november 2026:** het gegenereerde dashboard wordt na de omschakeling volledig opnieuw opgebouwd voor BMS 0, 2, 3, 4, 5 en 6.

**Huidige werking (2.5.2).** Met `install_dashboard: true` schrijft de add-on bij iedere start twee bestanden in de Home Assistant-configmap:

- `jkbms2mqtt/dashboard.yaml`: overzicht plus een detailpagina per pack.
- `jkbms2mqtt/packages/jkbms_aggregates.yaml`: de bank-templatesensoren.

Beide worden alleen berekend uit `bms_ids` en `dashboard_cells` ([`dashboard.py`][own-dashboard]). Entiteit-ID's volgen het patroon `<domein>.bms_<n>_<naam>`. De Controls-sectie volgt per regel de schrijfniveausensoren: bewerkbaar als het niveau aan staat, alleen-lezen als het uit staat.

**Wijzigingen:**

| Onderdeel | Nu | Nieuw |
| --- | --- | --- |
| Packlijst | `bms_ids` uit de configuratie | De bevestigde packs (§5.2): bij `auto` de waargenomen adressen, anders de allowlist |
| Moment van genereren | Alleen bij de start | Bij de start én zodra een nieuw pack bevestigd wordt |
| Packlijst bij herstart | — | De laatst bevestigde set wordt in `/data` bewaard. Zo levert een start zonder busverkeer geen leeg dashboard op en verdwijnt geen pack door een korte storing. Een pack verdwijnt alleen uit het dashboard als de gebruiker het verwijdert (zoals nu: "Removing a pack"). |
| Adres 0 | Niet toegestaan | `BMS 0`-pagina en `bms_0_*` in alle bank-templates |
| Controls in passieve modus | — | Geen codewijziging nodig: beide schrijfniveaus zijn `off` (§9.2), dus alle regels tonen alleen-lezen. Bovenaan komt één regel uit `sensor.jkbms2mqtt_mode`: *"Passive listening — settings are read-only."* |
| Nameplate in passieve modus | Model, firmware, serienummer | De master vraagt `0x161C` nooit op (capture 30 november). Deze velden blijven onbekend en tonen "Not available in passive listening"; geen nulwaarden. |
| Bank-templates | Vast aantal packs | Verwachte set = bevestigde set; volledigheid volgens `bank_completeness` (§7.2) |

**Volgorde bij de omschakeling op deze installatie:**

1. Migratiescript BMS 1 → BMS 0 (§5.1).
2. Add-on starten in `passive_listening`. Na twee cycli (ca. 10 s) zijn alle zes packs bevestigd en worden `dashboard.yaml` en het package opnieuw geschreven.
3. In Home Assistant: **Developer tools → YAML → Template entities** herladen, zodat de bank-templatesensoren `bms_0` gebruiken. Het YAML-dashboard laadt na een browserverversing.
4. Controleren met `dashboards/out/verify-entities.jinja` (Developer tools → Template): iedere verwachte entiteit bestaat. Daarna eventuele handgemaakte kaarten met `bms_1` aanpassen; het migratiescript somt ze op.

## 10. Uitvoering: eerst lokaal aantonen, daarna integreren

| Fase | Werk | Concreet resultaat / doorgangscriterium |
| --- | --- | --- |
| 1. Gateway controleren | Vaststellen dat de gateway transparant, ongevraagd verkeer doorgeeft en zelf geen busvragen of seriële heartbeat verstuurt. | Onderbouwde keuze van transport en gatewaymodus. |
| 2. Lokale ontvangst op de Mac | Een script opent uitsluitend de verbinding en slaat ontvangen bytes met tijdinformatie op. | Raw-capture en tijdlog; nul verzonden BMS-applicatiebytes. |
| 3. Offline analyseren | Frames herkennen, integriteit controleren, cyclustijden meten en adrescontext reconstrueren. | Beschrijving van de werkelijk waargenomen protocolvariant en onzekerheden. |
| 4. Packtoewijzing controleren | Ontvangen celrijen, spanning, stroom en instellingen vergelijken met de JK-app per fysiek pack. | Alle zes packs betrouwbaar onderscheiden, inclusief de eigen gegevens van master 0. |
| 5. Velddekking vastleggen | Per veld aangeven: ontvangen, afgeleid, eerder opgeslagen of ontbrekend. | Een dekkingsmatrix met eenheden, herkomst en actualiteitsregels. |
| 6. Ontvangstpad implementeren | Passieve transport-/decoderroute toevoegen en het gedeelde packmodel en MQTT-pad gebruiken. | Bestaande actieve modus blijft afzonderlijk functioneren. |
| 7. Replay en foutgevallen | Captures afspelen met splitsingen, samenvoegingen, ruis, afbrekingen, ontbrekende packs en reconnects. | Geen verkeerde packtoewijzing, geen verjongde data en geen uitgaande BMS-opdrachten. |
| 8. Live vergelijken | MQTT/HA-waarden vergelijken met de zes packs en de Cerbo; listener stoppen en herstarten. | Monitoring klopt en native JK/CAN-werking blijft stabiel. |

Wanneer fase 2 geen bytes oplevert, wordt eerst de gatewaymodus en de zichtbaarheid van het busverkeer onderzocht. Er wordt geen wake-upquery toegevoegd om de ontvangst toch op gang te krijgen.

De lokale capture hoeft in deze fase niet op de productie-MQTT-broker te publiceren. Zo kan de decoder worden gevalideerd voordat bestaande Home Assistant-entiteiten worden bijgewerkt.

### 10.1 Gerichte verificatie

De volgende verificaties dekken de concrete risico's van deze wijziging:

- Dezelfde capture levert dezelfde packwaarden op, ongeacht de verdeling over TCP-ontvangstblokken.
- Beschadigde, onvolledige en niet toewijsbare frames verversen geen meetwaarden.
- Een reconnect wist onvolledige framing- en toewijzingscontext.
- Wegvallen van één pack laat de andere packs actueel blijven, maar maakt vereiste banktotalen onvolledig.
- Een liveframe ververst niet het tijdstip van instellingen of apparaatinformatie.
- Directe MQTT-commandopogingen leveren een afwijzing en nul BMS-uitvoer op.
- Adres 0 publiceert als `BMS_0`; de migratie van §5.1 behoudt de historie van het oorspronkelijke pack 1.
- In passieve modus zijn alle controls onbeschikbaar en tonen beide schrijfniveausensoren `off`.
- Alarmaggregatie onderscheidt waar, onwaar en onbekend bij ontbrekende packs.
- Retained berichten en herstarts maken oude data niet opnieuw actueel.

### 10.2 Voortgang

| Fase | Status 30 november 2026 |
| --- | --- |
| 1. Gateway controleren | **Gereed.** Waveshare RS485 TO ETH (B), firmware V1.452, op RS485-2 van master 0. Instellingen: TCP Server, poort 502, Protocol None, 115200 8N1, Multi-host No, No-Data-Restart Disable. De TX-led bleef tijdens de captures uit. |
| 2. Lokale ontvangst | **Gereed.** Captures van 2 en 10 minuten; 0 bytes verzonden, 0 bytes niet herkend. |
| 3. Offline analyseren | **Gereed.** Cyclus mediaan 4,84 s (4,74–4,94 s). De master vraagt per slave `0x1620` (status) en `0x161E` (instellingen), probet adressen 1 en 7–15, en zendt zijn eigen frames met ACK-adres 0. `0x161C` (apparaatinfo) komt nooit voor. Frames zijn 300 bytes met `sum8`-checksum (1487/1487), gevolgd door een ACK van 8 bytes, zonder padding. |
| 4. Packtoewijzing | **Gereed voor live-waarden.** Spanning, stroom en SoC per adres (offsets 150, 158, 173) door de gebruiker vergeleken met de JK-app en goedgekeurd. Celrijen en instellingen nog niet vergeleken. |
| 4b. Instellingen | **Gereed.** Alle 34 instellingen van packs 0 en 2–5 uit de native frames zijn gelijk aan de via Modbus gelezen baselines (`scripts/captures/hw_evidence/BMS_<n>_baseline.json`, adres 0 = voormalig pack 1). Pack 6 wijkt alleen af in packcapaciteit (314 tegen 360 Ah); zijn statusframes bevestigen 314 Ah. |
| 5–7. Implementatie en replay | **Gereed in 2.6.0.** `protocol/jk_native.py`, `passive_listener.py`, `passive_source.py`; de opnames staan als testfixtures in `tests/fixtures/passive/` en worden in CI afgespeeld (opknippen in willekeurige stukken, byte voor byte, waarden en instellingen per pack). |
| Proef 3 en 4 | Open: JK-app geopend tijdens een capture; listener herstarten. |
| 8. Live vergelijken | Open: na installatie van 2.6.0. |

## 11. Acceptatiecriteria

De feature is gereed wanneer de onderstaande punten aantoonbaar zijn behaald. De lijst beschrijft toekomstige acceptatie; geen punt is met dit document afgevinkt.

- [ ] **Geen uitgaand BMS-verkeer:** bij starten, normaal bedrijf, stilte, reconnects en MQTT-commandopogingen worden nul BMS-applicatiebytes verzonden.
- [ ] **Zes fysieke packs:** alle verwachte adressen `0,2,3,4,5,6` worden afzonderlijk en betrouwbaar herkend.
- [ ] **Identiteit per busadres:** adres `x` publiceert als `BMS x`. De historie van het oorspronkelijke pack 1 staat na migratie onder `bms_0_*`; packs 2–6 houden hun identifiers.
- [ ] **Master en bank gescheiden:** eigen masterpackgegevens worden niet als banktotalen geïnterpreteerd.
- [ ] **Robuuste parser:** fragmentatie, gecombineerde frames en fouten leiden niet tot verkeerde packwaarden of packtoewijzing.
- [ ] **Eerlijke velddekking:** ontbrekende velden blijven onbekend en afgeleide waarden hebben een herkenbare herkomst.
- [ ] **Actualiteit per pack:** alleen geldige, toegewezen gegevens verversen de juiste gegevensgroep van het juiste pack.
- [ ] **Betrouwbare bankweergave:** onvolledigheid en alarmstatus worden volgens de beschreven regels verwerkt.
- [ ] **Home Assistant-continuïteit:** discovery, dashboards, historie en bestaande automatiseringen blijven aan dezelfde fysieke packs gekoppeld.
- [ ] **Onafhankelijke native regeling:** stoppen, starten en uitval van de listener verstoren de JK-master/CAN/Cerbo-werking niet tijdens de gecontroleerde proef.

## 12. Documentatie die bij implementatie moet worden bijgewerkt

| Onderwerp | Vereiste correctie of aanvulling |
| --- | --- |
| Adres 0 | Bestaand advies om adres 0 te vermijden begrenzen tot de actieve topologie; native masteradres 0 expliciet ondersteunen. |
| Poorten en bekabeling | Actieve UART1/Modbusroute onderscheiden van luisteren op de bestaande native master/slavebus. |
| Firmwareondersteuning | Uitspraken over vereiste firmware onderbouwen met geteste varianten; de eigen 15.41-observatie meenemen zonder universele compatibiliteit te claimen. |
| `BMS_master` | Duidelijk maken dat masterrol niet automatisch aggregatie betekent. |
| Ontbrekende blokken | Geen ontbrekende passieve velden met nul opvullen. |
| Banktemplates | Actualiteit, volledigheid, temperatuurbetekenis en alarmaggregatie documenteren. |
| Capture versus logging | `recording_enabled` niet presenteren als raw-capture/replayfunctie wanneer het alleen bestaande transactielogging betreft. |
| Schrijfcontrols | Permanente discovery en onbeschikbare controls beschrijven; backendafwijzing verplicht maken. |
| Migratie | Migratiescript BMS 1 → BMS 0, migratie van platte naar gegroepeerde opties en uitschakelen van orphan-cleanup tijdens de migratie beschrijven. |
| Configuratie | Gegroepeerde opties met labels en beschrijvingen (`translations/en.yaml`); per optie vermelden voor welke modus ze geldt. |

De eigen [README][own-readme], [dashboardplan][own-plan], [specificatiereferenties][own-specs] en [banktemplates][own-aggregates] vormen de startpunten voor deze wijzigingen.

## 13. Besluit voor de eerste versie

De voorgestelde eerste versie bevat `passive_listening`, packidentiteit per busadres met automatische detectie, een met captures gevalideerde ontvanger, actualiteit per gegevensgroep, gegroepeerde configuratie met leesbare labels, en controls die in passieve modus altijd onbeschikbaar zijn. De bestaande banktemplates worden aangepast voor volledigheid en betrouwbare alarmstatus.

De eerste concrete uitvoeringsstap is een lokale ontvangstproef via de gateway. De resultaten bepalen de decoder, de velddekking en de tijdgrenzen. Een aparte ontvangen bankbron en een ingebouwde capturefunctie blijven vervolgmogelijkheden waarvoor eerst bewijs en een afzonderlijk ontwerp nodig zijn.

## Bronnen en onderzochte versies

De verwijzingen hieronder leggen de basis van het ontwerp vast. Waar beschikbaar verwijzen ze naar de tijdens het onderzoek gebruikte commit. Links naar actuele documentatie of een ontwikkelbranch kunnen later wijzigen. De nieuwe configuratieopties in dit document zijn ontwerpkeuzes van dit project, geen overgenomen garantie van ondersteuning door de bronnen.

### Eigen repository

1. [README — architectuur en werking][own-readme].
2. [Add-onconfiguratie en schema][own-config].
3. [Configuratiecode][own-config-code].
4. [Applicatie- en pollingcode][own-app].
5. [MQTT en discovery][own-mqtt].
6. [Dashboardplan][own-plan].
7. [Banktemplates][own-aggregates].
8. [Specificaties en externe referenties][own-specs].

### Externe projecten en documentatie

9. [phinix — README en native master/slavecaptures][phinix], commit `247d4f21513f42b1fb2d3227913ec43e960314e0`.
10. [ciciban — actieve Modbusimplementatie][ciciban], commit `deb93c6beaf24121a113ef815bb882f9cd33b816`.
11. [syssi — PB-Modbusvoorbeeld][syssi-pb], commit `f13f7be4726ec07e9bf914c4512a5296f79b984e`.
12. [syssi — pull request 464][syssi-pr] en [txubelaxu-sniffercode][sniffer-code], onderzochte forkcommit `10ce72518fcd543dd5e5f62a5b36fc895c26af9a`.
13. [Jean-Luc/SmartPhoton — broadcastontvangst][jeanluc] en [configuratie][jeanluc-config], onderzochte versie 4.1.14, commit `ccd855e760b50484afc5ffff98cdfd3c666070e8`.
14. [Eerder master/broadcastdashboardontwerp][old-dashboard], commit `003585aedfb5339c05706451f6e5b225dab02bf5`.
15. [dbus-serialbattery — JK-PB-protocolanalyse][protocol-study], ontwikkelbranch; gebruikt als aanvullende referentie.
16. [Home Assistant — MQTT sensor en beschikbaarheid][ha-mqtt].
17. [Home Assistant — add-onconfiguratie en vertalingen][ha-app-config], commit `50b518898989b67bb76b69827f227aa6f0acd32a`.

[own-readme]: https://github.com/basmeerman/jkbms2mqtt/blob/ee86265232ecf354a1a5c85664fd24fbc0f858b0/jkbms2mqtt/README.md
[own-config]: https://github.com/basmeerman/jkbms2mqtt/blob/ee86265232ecf354a1a5c85664fd24fbc0f858b0/jkbms2mqtt/config.yaml
[own-config-code]: https://github.com/basmeerman/jkbms2mqtt/blob/ee86265232ecf354a1a5c85664fd24fbc0f858b0/jkbms2mqtt/src/jkbms2mqtt/config.py
[own-app]: https://github.com/basmeerman/jkbms2mqtt/blob/ee86265232ecf354a1a5c85664fd24fbc0f858b0/jkbms2mqtt/src/jkbms2mqtt/app.py
[own-mqtt]: https://github.com/basmeerman/jkbms2mqtt/blob/ee86265232ecf354a1a5c85664fd24fbc0f858b0/jkbms2mqtt/src/jkbms2mqtt/mqtt.py
[own-plan]: https://github.com/basmeerman/jkbms2mqtt/blob/ee86265232ecf354a1a5c85664fd24fbc0f858b0/dashboards/PLAN.md
[own-aggregates]: https://github.com/basmeerman/jkbms2mqtt/blob/ee86265232ecf354a1a5c85664fd24fbc0f858b0/dashboards/packages/jkbms_aggregates.yaml
[own-specs]: https://github.com/basmeerman/jkbms2mqtt/blob/ee86265232ecf354a1a5c85664fd24fbc0f858b0/jkbms2mqtt/docs/specifications/README.md
[phinix]: https://github.com/phinix-org/Multiple-JK-BMS-by-Modbus-RS485/blob/247d4f21513f42b1fb2d3227913ec43e960314e0/README.md
[ciciban]: https://github.com/ciciban/jkbms-PB2A16S20P/blob/deb93c6beaf24121a113ef815bb882f9cd33b816/JK16S-modbus-get-data.c
[syssi-pb]: https://github.com/syssi/esphome-jk-bms/blob/f13f7be4726ec07e9bf914c4512a5296f79b984e/esp32-jk-pb-modbus-example.yaml
[syssi-pr]: https://github.com/syssi/esphome-jk-bms/pull/464
[sniffer-code]: https://github.com/txubelaxu/esphome-jk-bms/blob/10ce72518fcd543dd5e5f62a5b36fc895c26af9a/components/jk_rs485_sniffer/jk_rs485_sniffer.cpp
[jeanluc]: https://github.com/jean-luc1203/jkbms-rs485-addon/blob/ccd855e760b50484afc5ffff98cdfd3c666070e8/README.md
[jeanluc-config]: https://github.com/jean-luc1203/jkbms-rs485-addon/blob/ccd855e760b50484afc5ffff98cdfd3c666070e8/config.yaml
[old-dashboard]: https://github.com/basmeerman/jkbms-rs485-addon-dashboards/blob/003585aedfb5339c05706451f6e5b225dab02bf5/docs/master-broadcast-mode.md
[protocol-study]: https://github.com/mr-manuel/venus-os_dbus-serialbattery/blob/master/bms-docs/JKBMS-PB.md
[ha-mqtt]: https://www.home-assistant.io/integrations/sensor.mqtt/
[own-dashboard]: https://github.com/basmeerman/jkbms2mqtt/blob/ee86265232ecf354a1a5c85664fd24fbc0f858b0/jkbms2mqtt/src/jkbms2mqtt/dashboard.py
[ha-app-config]: https://github.com/home-assistant/developers.home-assistant/blob/50b518898989b67bb76b69827f227aa6f0acd32a/docs/apps/configuration.md
