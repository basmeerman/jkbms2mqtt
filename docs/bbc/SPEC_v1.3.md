# Battery Bank Compact

Functioneel en technisch ontwerp voor Home Assistant — versie 1.3 — 1 december 2026

**Doel:** een concrete bouwspecificatie voor een coding agent. Dit document beschrijft het te bouwen dashboard; het is geen al geïnstalleerde of live gevalideerde implementatie. De ontwerpvoorbeelden gebruiken zes packs van 16 cellen en 314 Ah. Aantal packs, busadressen, celconfiguratie en capaciteit worden in de implementatie uit de installatie afgeleid of expliciet geconfigureerd.

**Kernbesluit:** native Home Assistant-views, één lokaal meegeleverde frontendmodule voor de accupresentatie, standaard Home Assistant-kaarten voor gewone historie en instellingen, en de bestaande jkbms2mqtt-backend voor discovery en duurzame metingen. Er zijn voor de basisversie geen extra HACS-projecten nodig.

De woorden **moet** en **mag niet** zijn acceptatie-eisen. Een **voorstel** is een expliciet gekozen implementatierichting die de coding agent alleen met een onderbouwde reden mag vervangen. De illustratieve waarden zijn geen nieuwe BMS-instellingen of elektrische grenswaarden.

**Verwerkt in versie 1.1:** alle dashboardteksten in het Engels; DC-stroom in A en energie in kWh zonder dubbele DC-vermogensvelden; BMS-statusnamen Charge/Discharge/Balance; kleurlegenda op ieder tabblad met rode MIN- en groene MAX-markering; verplichte bankaggregatie bovenaan Capacity en veldlegenda onderaan; alle BMS-instellingen direct zichtbaar zonder uitklapmenu.

**Verwerkt in versie 1.2:** expliciete themakleuren voor alle titels, sectiekoppen en tekst; instellingen en diagnostiek in één verticale kolom op iedere schermbreedte; onder iedere leesbare instellingnaam een subtieler weergegeven herkenningslabel uit de JK BMS-app/software, met een gecontroleerde koppeling aan dezelfde broninstelling.

**Verwerkt in versie 1.3:** Lifetime als standaard voor capaciteitsontwikkeling, periodekeuze, cumulatieve gebruiksgegevens, jaarlijkse ontwikkeling, blijvende historie en optionele gecontroleerde import van bestaande HA-historie.

## 1 Doel en uitgangspunten

Het dashboard wordt af en toe geopend om snel te beantwoorden:

1. Is de volledige bank bereikbaar en meldt een BMS een probleem?
2. Welk pack wijkt af in SoC, stroom, temperatuur of celspreiding?
3. Welke cel of instelling verklaart een opvallend pack?
4. Hoe ontwikkelt het gebruik en de beschikbare capaciteit zich?

De primaire informatiehiërarchie is **bank → pack → cel en instellingen**. De eerste pagina moet bij zes packs op een normaal desktopscherm een compact overzicht geven. Een telefoon mag verticaal scrollen; leesbaarheid gaat daar voor alles op één scherm persen.

Energiesturing, tarieven, laadplanning, terugleverstrategie, PV-voorspellingen en optimalisatie van het hele huis vallen buiten deze versie. Wel zichtbaar: de actuele DC-stroom in A en de gemeten energie in kWh die door de accu is gegaan. Dat zijn diagnostische gebruiksgegevens.

Het dashboard verzint geen samengestelde gezondheidsscore. Het toont de onderliggende signalen, de herkomst van capaciteit en de kwaliteit van de data. Een laag laadpercentage is op zichzelf geen defect. Een grootste of kleinste celwaarde is op zichzelf geen alarm.

### Taal en eenheden voor alle schermen

Alle dashboard-eigen teksten zijn **Engels**: titels, labels, statussen, grafiekassen, legenda's, meldingen, lege toestanden en toegankelijkheidsteksten. Deze ontwerpdocumentatie blijft Nederlands, met de exacte Engelse UI-labels waar relevant. Een zichtbare packnaam is gebruikersdata en hoeft niet vertaald te worden.

Native Home Assistant-componenten en systeemdialogen volgen de HA-profieltaal. Voor een volledig Engelse weergave van ook die onderdelen wordt het dashboard gebruikt en gevalideerd met de HA-profieltaal English. Eigen kaarttitels en entitynamen worden expliciet Engels geconfigureerd. De implementatie wijzigt de profieltaal niet automatisch en gebruikt geen private locale-overschrijvingen. [11]

| Context | UI-afspraak |
|---|---|
| DC-stroom | `Current` in A; de bankkop gebruikt `Bank current` |
| DC-energie | `Charged energy` en `Discharged energy` in kWh |
| DC-vermogen | Geen W-/kW-veld, tegel, tooltip of grafiek op enig tabblad; stroom is de zichtbare actuele gebruiksmaat |
| AC, indien later toegevoegd | `AC current` in A en `AC power` in W, afzonderlijk benoemd |
| Spanning | V voor bank/pack/cellen; mV voor celspreiding |
| Capaciteitsreferentie | Ah voor de BMS-/naamplaatcapaciteit en kWh voor de energiecapaciteit; Ah heet geen energie |
| Overige diagnose | SoC/SoH in %, temperatuur in °C en cycli als aantal |

Een technisch intern DC-vermogenssignaal mag voor energie-integratie blijven bestaan. Het verbod betreft de zichtbare dubbele DC-vermogenspresentatie; de kWh-berekening blijft V × I over tijd gebruiken. Deze versie voegt geen AC-pagina toe.

## 2 Tabbladen en navigatie

Dashboardtitel: **Battery Bank Compact**. Voorgestelde dashboardroute: `/battery-bank-compact`.

| Volgorde | Tabblad | Route | Inhoud |
|---|---|---|---|
| 1 | Bank | `/battery-bank-compact/bank` | Bankstatus en compacte gestapelde packregels |
| 2 | Overview | `/battery-bank-compact/overview` | Alle packs als uitgebreide kaarten in Battery Pack Card-stijl |
| 3 | Capacity | `/battery-bank-compact/capacity` | Capaciteit, gebruik, historie en meetkwaliteit per pack |
| 4 tot en met 3 + N | Naam van het pack | `/battery-bank-compact/pack-<pack_id>` | Volledige details van precies dat pack |

`pack_id` is een stabiele, URL-veilige interne identiteit. Een zichtbare naam zoals `Pack 01 · Master` staat los van deze identiteit. Het actuele busadres blijft in de details zichtbaar. Het huidige jkbms2mqtt gebruikt het werkelijke busadres; adres 0 is dus BMS_0, zonder impliciete omzetting naar BMS_1. [1][2]

### Navigatie-eisen

- Alle packregels en packkaarten op Bank, Overview en Capacity openen hetzelfde detailtabblad van dat pack.
- Packdetailpagina's zijn gewone zichtbare HA-views. Gebruik hiervoor geen `subview: true`.
- Een directe URL, browser terug en herladen werken. De geselecteerde tab blijft herkenbaar.
- De naam van een pack mag veranderen zonder dat route, historie of identiteit verandert.
- Gebruik de native HA-tabstrip. Bij veel packs blijft ieder tabblad bereikbaar, ook op mobiel.
- Op de drie overzichtspagina's is de hele packpresentatie één primaire navigatieactie. Geneste klikdoelen mogen deze actie niet onbedoeld onderscheppen.
- Op een detailpagina mogen meetwaarden de normale Home Assistant More info-weergave openen.
- De volgorde van packs is stabiel. Standaard de vastgelegde installatievolgorde; een expliciete gebruikersvolgorde mag dit vervangen. Sorteer niet steeds opnieuw op SoC of alarmen.
- Bij nul ontdekte packs blijven Bank, Overview en Capacity bestaan met een begrijpelijke lege toestand.

HA ondersteunt views en native navigatieacties. Voor eigen elementen is een kleine geteste navigatieadapter nodig; een echte interne URL-link is de terugvaloptie. Geen zelfgebouwde router. [7][8]

## 3 Bank

### Indeling

Van boven naar beneden:

1. Een compacte bankkop met totale SoC, DC-stroom, nominale energie, beschikbaarheid en alarmstatus.
2. Een rustige contextregel met de belangrijkste spreidingen en het tijdstip van de laatste gegevens.
3. Eén stapel horizontale packregels, in de vormtaal van de gestapelde accuweergave.
4. Een altijd zichtbare legenda onderaan met kleurbetekenis, stroomrichting en uitleg van bank-SoC.

De compacte packregels gebruiken dezelfde oppervlakken, accuvorm, kleuraccenten en statuslabels als de uitgebreide Battery Pack Card. De pagina krijgt geen permanent zwarte kast wanneer HA op een licht thema staat.

### Bankkop

| Veld | Betekenis en presentatie |
|---|---|
| State of charge | Naar nominale energie gewogen BMS-SoC; geen onverklaard woord Weighted in de kop |
| Bank current | Som van actuele packstromen in A; teken én tekst Charging/Discharging/Idle |
| Packs reporting | Bijvoorbeeld `6 / 6 current`; teller en verwachte set zichtbaar |
| BMS alarms | `No BMS alarms` of aantal meldende packs; nooit geruststellend groen bij ontbrekende alarmdata |
| Nominal bank capacity | Som van de vastgelegde nominale packenergie in kWh, expliciet een nominale referentie |

De legenda legt State of charge uit: `Pack SoC weighted by nominal energy. Equal-size packs contribute equally.` Bij dezelfde nominale spanning is dat gelijk aan wegen naar Ah. Bij zes gelijke packs is de bank-SoC dus het gewone gemiddelde. Een pack van 400 Ah telt bij dezelfde nominale spanning twee keer zo zwaar als een pack van 200 Ah. De formule staat in hoofdstuk 9.

Een compacte tweede regel toont:

- het SoC-bereik van de packs, in procentpunten;
- de grootste **celspreiding binnen één pack**, inclusief packnaam;
- de hoogste beschikbare pack-/probetemperatuur, inclusief packnaam;
- desgewenst de DC-busspanning uit een expliciet gekozen sensor; zonder die sensor de mediaan van packspanningen, duidelijk zo benoemd.

### Compacte packregel

Elke regel toont minimaal:

| Groep | Velden |
|---|---|
| Identificatie | Naam, eventueel Master-label, beschikbaarheid en leeftijd van de data |
| Accu | Kleine accuvorm met SoC-percentage en vulling |
| Gebruik | Current in A, Voltage in V en Charging/Discharging/Idle; geen DC Power |
| Conditie | Celspreiding in mV, hoogste probetemperatuur en concrete alarmstatus |
| BMS-status | Charge ON/OFF, Discharge ON/OFF en Balance ON/OFF, met bronbetekenis volgens hoofdstuk 4 |

Dezelfde velden staan op dezelfde plek in elke rij. Op kleinere breedtes vouwen velden naar een tweede regel. De naam, SoC, stroom, celspreiding en alarm-/datastatus behouden de hoogste prioriteit.

Er staat geen verplichte matrix van alle 96 cellen op Bank. Die details horen op Overview en op de packpagina's. Er worden op Bank ook geen tientallen verborgen historiegrafieken geladen.

### Aandacht zonder valse alarmen

Een informatielabel zoals `Largest cell delta · Pack 03` mag een opvallend pack aanwijzen. Het label beweert niet dat die spreiding een defect is. De rode MIN-celrand is een relatieve extremummarkering. Een alarm krijgt daarnaast een expliciete alarmtekst en icoon, zodat het niet met een MIN-markering wordt verward. Eventuele diagnostische waarschuwingen moeten hun regel, actuele waarde en grens kunnen tonen.

Verschillende packstromen mogen worden vergeleken, maar worden niet automatisch als slechte stroomverdeling aangemerkt. Capaciteit, SoC, temperatuur en laden/ontladen moeten bij de beoordeling zichtbaar blijven. Een stroomaandeel in procenten wordt niet getoond als de netto bankstroom vrijwel nul is of packs tegengestelde stroomrichtingen hebben.

Bij tegengestelde richtingen verschijnt in de bankkop/contextregel `Mixed current directions`; de betreffende packregels tonen ieder hun eigen laad- of ontlaadrichting.

## 4 Overview

Overview toont **alle niet-gearchiveerde packs als uitgebreide accukaarten**, gebaseerd op de door de gebruiker aangewezen Battery Pack Card. Gebruik op desktop in beginsel twee kaarten naast elkaar, op smallere schermen één. Een derde kolom mag alleen wanneer celwaarden en labels leesbaar blijven. [4]

### Vaste opbouw van de packkaart

1. **Kop:** packnaam, busadres of Master-label, beschikbaarheid, alarmindicatie.
2. **Accuvorm:** verticale SoC-vulling met percentage; resterende en nominale Ah duidelijk benoemd.
3. **Meetvlakken:** Voltage, Current, Balance current, Cell delta, Cycles en Last data; geen DC Power. Temperaturen blijven in hun eigen sectie.
4. **Statuslabels:** Charge ON/OFF, Discharge ON/OFF, Balance ON/OFF en eventuele BMS-alarmen.
5. **Cellen:** alle aanwezige cellen met celnummer en spanning; MIN/MAX-markering; samenvatting minimum, maximum, gemiddelde en delta.
6. **Voetregel:** leeftijd van de gegevens, looptijd indien beschikbaar, relevante bron-/kwaliteitsmelding.

De kaart op Overview en de kaart bovenaan een packdetail gebruiken **dezelfde renderer en dezelfde velden**. Het verschil is de primaire klikactie en eventueel de beschikbare breedte. Er mogen geen twee onafhankelijk onderhouden ontwerpen ontstaan.

Onderaan Overview staat een vaste Color legend met dezelfde kleurbetekenis als op Bank en de packtabbladen. De legenda staat buiten de klikbare packkaarten en blijft leesbaar zonder hover of extra actie.

### BMS-statusnamen en bronbetekenis

De compacte labels volgen de referentiekaart en gebruiken **Charge**, **Discharge** en **Balance**, met **ON**, **OFF** of **UNKNOWN**. Gebruik geen vertalingen zoals Laad-FET aan, Ontlaad-FET aan of Balancer in rust. [4]

| UI-label | Bron en betekenis |
|---|---|
| Charge ON/OFF | Werkelijke charge-MOSFET-status uit de BMS; ON is niet automatisch bewijs dat er nu laadstroom loopt |
| Discharge ON/OFF | Werkelijke discharge-MOSFET-status; de gemeten Current bepaalt de actuele stroomrichting |
| Balance ON/OFF | De BMS balance-switch: de balanceerfunctie staat aan of uit |
| Balance current | Actuele balanceerstroom in A; apart van de ingeschakelde functie |
| Balancing state | Actuele activiteit, onder de normale BMS-diagnostiek; ON/OFF/UNKNOWN |
| Heater ON/OFF | Alleen opnemen wanneer een ondersteunde en geverifieerde bron bestaat |

Als balance-switch niet ontvangen is, toont de kaart Balance UNKNOWN. Gebruik niet ongemerkt balancing_state als vervanger: die twee signalen betekenen iets anders.

### Cellen en temperaturen

- Celspanningen worden in V met drie decimalen weergegeven; spreiding in mV.
- Celnummering is expliciet en volgt de bron. Geen omnummering op volgorde van spanning.
- Bij 16 cellen is 2 × 8 geschikt op een brede kaart en 4 × 4 op een smalle kaart. De renderer ondersteunt het werkelijke celaantal en is niet op 16 vastgezet.
- MIN krijgt een rode celrand en rood accent bij de minimumwaarde; MAX een groene celrand en groen accent bij de maximumwaarde, zoals in de referentie. Beide hebben ook de tekst MIN/MAX; kleur is niet de enige aanwijzing.
- Bij gelijke waarden mogen meerdere cellen dezelfde extremummarkering krijgen. Een ontbrekende cel telt niet als 0 V mee.
- MOSFET-temperatuur en externe probes zijn afzonderlijk benoemd. Ontbrekende of niet aangesloten probes worden niet als 0 °C weergegeven.
- Draadweerstand wordt alleen getoond wanneer beschikbaar, met UI-label **Wire resistance**. De legenda verklaart dat dit balanceerleidingweerstand is, geen interne celweerstand.
- Een laadfase zoals Bulk/Float mag alleen verschijnen als daar een geverifieerde bron voor is. De onderzochte Modbus-entitycatalogus levert die fase niet; leid haar niet af uit een enkele spanning. [3]

## 5 Capacity

Capacity gebruikt de overzichtelijkheid van de Marstek Capacity Monitor: één consistente capaciteitskaart per pack, een herkenbare referentie, historie en expliciete meetkwaliteit. De vormgeving blijft die van Battery Bank Compact. De Marstek-integratie wordt niet als runtimeafhankelijkheid geïnstalleerd. [5]

### Verplichte paginaopbouw

1. **Battery bank capacity:** een verplichte aggregatie bovenaan voor de hele verwachte bank.
2. De capaciteitskaarten van alle packs, ieder klikbaar naar het eigen packtabblad.
3. **Field legend:** zichtbare Engelse uitleg van ieder getoond capaciteitsveld.
4. **Color legend:** dezelfde contextgebonden kleurbetekenis als op de andere tabbladen.

### Bankaggregatie bovenaan

| English label | Inhoud |
|---|---|
| Estimated bank capacity | Som van de actuele capaciteitsinschattingen van alle verwachte packs, in kWh |
| Nominal bank capacity | Som van de nominale packenergie, in kWh |
| Estimate / nominal | Totale geschatte kWh gedeeld door totale nominale kWh, als percentage; geen gemiddelde van percentages |
| Estimate availability | Aantal packs met bruikbare schatting / aantal verwachte packs |
| Result date range | Vroegste en laatste datum van alle trajecten die bijdragen aan de getoonde packmedianen |
| Status | Estimated, Provisional of Incomplete |
| Charged energy / Discharged energy | Gebruik in kWh over hetzelfde zichtbare periodevenster en dezelfde DC-meetgrens |
| Data coverage | Dekking van dat gebruiksvenster; een ontbrekende registratie is geen nulgebruik |

De volledige bankinschatting wordt alleen getoond als alle verwachte packs een bruikbaar resultaat volgens dezelfde estimatormethode hebben. Per-packkalibraties mogen numeriek verschillen; de methode en DC-meetgrens moeten vergelijkbaar zijn. Binnen een packmediaan worden onverenigbare kalibratieperiodes niet gemengd.

Een ontbrekend resultaat geeft `Estimated bank capacity —` en Status Incomplete. Een optioneel `Available subtotal · 5/6 packs` wordt duidelijk als subtotaal gepresenteerd; het heet geen totale bankcapaciteit. Een percentage bij dat subtotaal gebruikt uitsluitend de nominale capaciteit van dezelfde vijf packs. De statusprioriteit is **Incomplete → Provisional → Estimated**: alleen bij een volledige bank wordt Provisional gebruikt wanneer minstens één pack minder dan drie geldige trajecten heeft.

Een vandaag offline pack kan een oudere geldige capaciteitsinschatting bijdragen. Het bijbehorende datumbereik blijft zichtbaar; de historische schatting staat los van actuele bereikbaarheid. Resultaten van verschillende dagen zijn geen gelijktijdige capaciteitstest van de hele bank.

### Capaciteitskaart per pack

| Element | Verplichte inhoud |
|---|---|
| Kop | Packnaam en een directe link naar het packtabblad |
| Hoofdwaarde | Estimated capacity in kWh: mediaan van maximaal drie geldige trajecten volgens hetzelfde profiel, of `No valid estimate yet` |
| Herkomst | `Estimate based on DC energy and BMS SoC` |
| Referentie | Nominale kWh en Ah, met bron; percentage van nominaal volgens de schatting |
| Zekerheid | Aantal geldige trajecten, datum laatste traject en spreiding tussen resultaten |
| Gebruik | Charged energy en Discharged energy in kWh over het gekozen gebruiksvenster; Ah alleen voor apart benoemde BMS-capaciteitsgegevens |
| Trend | Echte resultaatpunten door de tijd, met nominale referentielijn |
| Datakwaliteit | Dekking, onderbrekingen, voorlopig/geen resultaat en reden van afwijzing |

De vulling of balk voor capaciteit is gelabeld als Estimate / nominal. Deze wordt visueel niet verward met de actuele SoC-vulling. Gebruik geen extra grote groene `100% healthy`-badge.

De eerste versie toont minimaal het gebruik van de afgelopen 24 uur en sinds de start van monitoring, plus de laatste capaciteitsresultaten. De detailpagina bevat de volledige recente resultatenlijst en maandtotalen. Dat voorkomt dat een gebruiker capaciteitshistorie alleen kan bekijken wanneer een browser open heeft gestaan.

### Historische capaciteitsontwikkeling (bank en pack)

Plaats bovenaan Capacity, na de bankaggregatie, een gedeelde periodekeuze **30 days / 90 days / 1 year / Lifetime**, standaard Lifetime. De selectie stuurt de banktrend en alle packtrends. Dezelfde selectie staat in de capaciteitssectie van ieder packdetail. De actuele hoofdwaarde blijft de mediaan van maximaal drie laatste geldige trajecten volgens het actuele profiel, ongeacht de geselecteerde historieperiode. Een lege periode toont `No capacity results in this period`, niet een vlakke fictieve lijn.

Toon echte resultaatpunten op hun werkelijke datum, met nominale referentielijn en desgewenst een afzonderlijk herkenbare mediaantrend. De banktrend gebruikt de som van de laatst beschikbare geldige packschattingen op ieder resultaatmoment, uitsluitend indien alle destijds verwachte packs een vergelijkbare schatting hebben. Toon de leeftijd en datumspreiding van de bijdragen; dit is geen gelijktijdige banktest. Een nieuwe configuratie (toevoeging, verwijdering, vervanging, nominale wijziging of onverenigbaar meetprofiel) begint een nieuw vergelijkingssegment. Verbind segmenten niet alsof een wijziging in bankomvang slijtage of herstel is. Bewaar eerdere segmenten zichtbaar met configuratie en nominale referentie. Een tijdelijk offline pack verandert de configuratie niet.

| English label | Inhoud |
|---|---|
| Monitoring since | Startdatum van de betrouwbare dataverzameling; import kan de vroegste beschikbare datum vervroegen, met herkomst zichtbaar |
| First valid capacity estimate | Eerste geldige trajectschatting met datum en profiel; voor de bank eerste complete vergelijkbare aggregatie binnen het segment |
| Lifetime capacity change | (Actuele schatting / eerste vergelijkbare geldige schatting - 1) × 100%; voorlopig zolang de actuele schatting voorlopig is; geen waarde bij ontbrekende of onvergelijkbare referentie |
| Lifetime charged energy | Cumulatief geregistreerde geladen DC-kWh sinds monitoring begon |
| Lifetime discharged energy | Cumulatief geregistreerde ontladen DC-kWh sinds monitoring begon |
| Equivalent full cycles | Per pack ontladen Ah / nominale Ah binnen de bijbehorende nominale configuratie; voor de bank per interval som van ontladen Ah / som van nominale Ah van destijds verwachte packs (parallelle bank met gelijke nominale spanning), opgeteld over de levensduur; bij andere nominale spanningen gebruik een expliciet energiegebaseerd profiel en label dat afzonderlijk |
| Annual capacity development | Per kalenderjaar eerste en laatste vergelijkbare schatting, procentuele verandering, aantal resultaten en datumbereik; geen annualisering bij onvoldoende metingen |
| Lifetime accepted runs | Aantal geldige trajecten sinds monitoring begon; op bankniveau expliciet aantal packtrajecten, niet aantal banktests |

Deze lifetime-velden zijn onafhankelijk van het gekozen grafiekvenster. Toon daarnaast gebruik en datadekking voor de geselecteerde periode, en behoud de bestaande 24-uurswaarden. Voor langere gebruiksvensters op basis van dagtotalen gebruik volledige lokale kalenderdagen met expliciete start/einddatum; presenteer geen schijnprecisie voor niet-bewaarde deelintervallen. Bij een veranderende bankconfiguratie blijft cumulatieve geregistreerde energie van destijds verwachte packs behouden, inclusief later gearchiveerde packs; toon dekking per verwacht pack-tijdinterval en meld ontbrekende registratie. Toon EFC als geregistreerd gebruik, niet als volledige fysieke levensduur vóór monitoring. Houd BMS cycle count afzonderlijk. Bij gebrek aan vergelijkbare jaarlijkse meetpunten staat `Insufficient results`.

Resultaten en jaarsamenvattingen zijn ook op het packdetail beschikbaar. Gebruik lokale, begrensde opvraging/paginering voor volledige historie; geen onbeperkte MQTT-payload of nieuwe externe grafiekdependency. Bij veel meetpunten mag de renderer de zichtbare grafiek vereenvoudigen met behoud van extrema en segmentgrenzen; volledige resultaten blijven raadpleegbaar.

### Verschillende grootheden blijven gescheiden

| Grootheid | UI-label | Interpretatie |
|---|---|---|
| Naamplaat-/geconfigureerde referentie | Nominal capacity | Vaste referentie voor vergelijking |
| BMS-SoH | BMS SoH | Door de BMS gerapporteerde waarde |
| Geïntegreerde energie over een interval | Discharged energy / Charged energy | Werkelijk uit de ontvangen DC-samples berekend |
| Energie gedeeld door een SoC-daling | Estimated capacity | Afhankelijk van de kwaliteit en kalibratie van BMS-SoC |
| Apart gevalideerde capaciteitstest | Capacity test | Alleen aanwezig als zo'n resultaat inclusief testprofiel bestaat |

De automatische schatting mag boven 100% van nominaal uitkomen en wordt dan niet afgekapt. Dat is een reden om referentie, meetomstandigheden en SoC te bekijken; geen reden om de data cosmetisch te corrigeren.

### Veldlegenda onderaan Capacity

De Field legend staat direct in de pagina, niet achter een tooltip, menu of uitklapveld. Zij verklaart ieder daadwerkelijk getoond veld. Gebruik dezelfde definities op de individuele packpagina. Onderstaande Engelse teksten vormen het contract; velden die niet op een scherm voorkomen hoeven daar geen extra legenda-item te krijgen.

| English label | English definition |
|---|---|
| Estimated bank capacity | Sum of the current capacity estimates for all expected packs. |
| Nominal bank capacity | Combined configured nameplate energy of all expected packs. |
| Estimate / nominal | Estimated capacity as a percentage of nominal capacity; not independently measured SoH. |
| Estimate availability | Packs with a usable estimate compared with all expected packs. |
| Result date range | Earliest and latest dates of all contributing runs; packs were not necessarily measured together. |
| Status | Estimated, Provisional, or Incomplete, according to result availability and contributing run counts. |
| Estimated capacity | Median of up to three valid run estimates based on DC energy and BMS SoC. |
| Nominal capacity | Configured nameplate capacity in Ah and kWh; a fixed reference. |
| Accepted runs | Valid runs used in the estimate, from 1/3 to 3/3; fewer than three is provisional. |
| Last result | End date of the latest accepted run used in the estimate. |
| Result range | Lowest and highest contributing estimates; not a confidence interval. |
| Charged energy | Recorded DC energy entering the pack during the selected period, in kWh. |
| Discharged energy | Recorded DC energy leaving the pack during the selected period, in kWh. |
| Period | Exact time window covered by the usage figures. |
| Data coverage | Share of the selected period covered by valid integration intervals. |
| Measurement gaps | Intervals without sufficient valid samples; missing energy is not assumed to be zero. |
| Start / end SoC | BMS-reported charge percentages at the selected run endpoints. |
| Net discharged energy | Discharged energy minus permitted charging within the run. |
| Run estimate | Net discharged kWh divided by the SoC drop expressed as a fraction. |
| Temperature | Pack-probe temperature during the run; cold results alone do not indicate damage. |
| Discharge current | Pack current during the run, in A, showing the load context. |
| Remaining capacity | Remaining charge reported by the BMS, in Ah; not an independent capacity measurement. |
| BMS SoH | Health value reported by the BMS, separate from the automatic estimate. |
| BMS cycles | Cycle count reported by the BMS. |
| EFC since monitoring | Recorded discharged Ah divided by nominal Ah since monitoring started. |
| Profile | Versioned estimator rules and calibration context. |
| Rejected run | Excluded trajectory with its recorded rejection reason. |
| Capacity test | Separately validated capacity result with its own test profile, if available. |
| Monitoring since | Earliest reliable recorded monitoring date, including verified imported data if available. |
| First valid capacity estimate | First comparable valid estimate and its date. |
| Lifetime capacity change | Percentage change from the first comparable estimate; not an independent health measurement. |
| Lifetime charged energy | Recorded DC energy entering the pack or bank since monitoring began. |
| Lifetime discharged energy | Recorded DC energy leaving the pack or bank since monitoring began. |
| Equivalent full cycles | Recorded discharged Ah relative to nominal Ah, accumulated across applicable configuration intervals; not the BMS cycle counter. |
| Annual capacity development | First and last comparable estimates within each calendar year, with change and run count. |
| Lifetime accepted runs | Total accepted pack runs; bank count is not a count of simultaneous bank tests. |
| Configuration segment | Period with comparable pack membership, nominal reference and estimator profile. |
| Imported history | Historical data reconstructed from verified Home Assistant records, with provenance and coverage. |

## 6 Detailtab per pack

De verticale volgorde is bindend:

1. Uitgebreide packkaart in Battery Pack Card-stijl.
2. Historie van stroom en spanning, met aanvullende elektrische/thermische diagnose.
3. Capaciteitsanalyse en gebruik van dit pack.
4. Alle beschikbare BMS-details en instellingen uit het huidige dashboard.
5. Een zichtbare legenda met kleurbetekenis en de relevante velddefinities.

### Historie met Victron als functionele referentie

De referentie is de leesbaarheid van Victron-tijdreeksen: duidelijke grootheden, gelijke tijdvensters, overzichtelijke lijnen en verklarende context. Het is geen eis om het hele VRM-portaal of alle zoominteracties na te bouwen. [6]

Verplicht:

- packstroom in A;
- packspanning in V;
- SoC in %;
- celspreiding in mV of V met expliciete eenheid;
- minimum- en maximumcelspanning in V;
- beschikbare packprobes en MOSFET-temperatuur in °C, herkenbaar benoemd.

Current in A en Voltage in V krijgen afzonderlijke grafieken met dezelfde tijdsperiode. Er komt geen DC-vermogensgrafiek in W of kW, ook niet als optionele extra. Gebruik in de capaciteitssectie kWh voor energie en A voor de belastingscontext.

**Voorstel voor v1:** standaard 24 uur; één kleine selectie `6 hours / 24 hours / 7 days` voor deze sectie. De lokale module mag hiervoor via de gedocumenteerde card helpers native history-kaarten aanmaken en configureren. Native kaarten blijven verantwoordelijk voor het tekenen en ophalen van de historie. Als een ondersteunde HA-versie de helperroute niet betrouwbaar ondersteunt, blijven vaste native 24-uurskaarten werken en is de beperking gedocumenteerd. [9]

Gebruik maximaal het door HA ondersteunde aantal entities per history-kaart; de actuele documentatie noemt acht. Toon voor diepere celanalyse standaard min/max en delta, plus maximaal een beperkte selectie cellen per grafiek. Zet niet alle 16 of 96 cellen in één native kaart. [10]

Oudere gegevens kunnen uit geaggregeerde statistieken komen. Gebruik de bron-/resolutie-informatie die de native kaart daadwerkelijk beschikbaar stelt. Vermeld anders bij het historische venster dat oudere gegevens uit geaggregeerde uurstatistieken kunnen komen. Benoem een exacte resolutie alleen wanneer deze aantoonbaar bekend is; lees hiervoor geen private kaartinternals uit. Een uurgemiddelde is geen volledige registratie van korte stroompieken. Ontbrekende historie verschijnt als geen data of als onderbreking. Een oude waarde mag niet als een nieuwe meting worden voorgesteld.

### Capaciteitsdetails

Onder de historie staan dezelfde capaciteitskaart en dezelfde berekeningsresultaten als op Capacity, aangevuld met:

- resultatenlijst met begin/eindtijd, begin/eind-SoC, gemeten energie in kWh, afgeleide schatting, temperatuur en stroom in A;
- geldig/ongeldig/voorlopig met een concrete reden;
- vergelijking met de nominale referentie en, indien aanwezig, een eigen vastgelegde beginmeting;
- gebruik per maand en sinds monitoring begon;
- BMS-cycli apart van eventuele berekende equivalente volledige cycli;
- ingestelde meetprofielversie en begin van de dataverzameling.

De trend toont alleen werkelijke meet-/schattingsmomenten. Trek geen dagelijkse punten uit één maandenoud resultaat. Als een lijn punten verbindt, is duidelijk dat dit een visuele verbinding is en geen meting op alle tussenliggende dagen.

### BMS-details en instellingen

Gebruik de bestaande entity- en registercatalogus als bron. De coding agent controleert de inventaris tegen de actuele checkout en levert bij oplevering een dekkingslijst. Er mag door het nieuwe ontwerp geen bestaande instelling verloren gaan. Alle instellingen en diagnostiek worden direct weergegeven, gegroepeerd onder vaste Engelse koppen. Geen dropdown, accordion, ingeklapte sectie, details-element, verborgen instellingenpaneel of verplichte extra klik.

Logische groepen zijn identificatie/diagnostiek, laden en ontladen, balanceren, SoC/capaciteitsinstellingen, spanningsgrenzen, stroomgrenzen, temperatuurgrenzen en overige ondersteunde functies. Toon alleen werkelijk ondersteunde functies, maar geef bij een verwachte ontbrekende waarde aan waarom deze niet beschikbaar is.

In passive listening kunnen bijvoorbeeld apparaatinformatie en extra temperatuurkanalen ontbreken omdat de master die niet over de beluisterde bus opvraagt. Het dashboard toont dan `Not received from this source`; het schakelt niet alsnog active polling in om een schermveld te vullen. [2]

Gebruik native Entities-kaarten en hun normale controls waar mogelijk. De instellingen staan onder de capaciteitsanalyse en mogen de packpagina langer maken; normale verticale paginascroll is de bedoelde bediening. De eerste versie hoeft geen nieuwe BMS-editor, adviesfunctie of automatisering voor instellingen te bouwen. In het ontwerpvoorbeeld worden alle geïnventariseerde velden getoond; niet beschikbare waarden staan als Not received met de eenheid en worden niet door fictieve veiligheidsgrenzen vervangen.

### Instellingen in één kolom en herkenbare BMS-labels

Alle instellingengroepen en diagnostiek staan **onder elkaar in één kolom**, ook op tablet en brede desktopschermen. Sectiekoppen blijven toegestaan en alle rijen zijn direct zichtbaar. Er komen geen twee naast elkaar geplaatste lijsten, instellingenkaarten of groepen. Binnen één rij staan het labelblok links en de bijbehorende waarde of bestaande control rechts; dit is één instelling, geen tweede instellingenlijst.

Elke instellingenrij bevat twee gekoppelde namen: een leesbare Engelse hoofdnaam en daaronder een secundair label in de vorm `BMS: <app-label>`. De secundaire tekst gebruikt de secundaire themakleur, is iets kleiner dan de hoofdnaam en behoudt minimaal 4,5:1 contrast op het werkelijke oppervlak. Gebruik geen lage opacity die de tekst in dark mode onleesbaar maakt. Lange namen mogen afbreken; op smalle schermen mag de waarde onder het labelblok komen, zonder horizontale scroll of afgekorte herkenningsnaam.

De koppeling loopt via de vaste Source key uit de instellingeninventaris, nooit via de positie in een lijst of een gok op basis van een afkorting. De appnaam is herkenningstekst; ze wijzigt geen register, entity, eenheid, waarde of bestaande schrijfbeperking. Beveiligingsdrempel, hersteldrempel, vertraging en hersteltijd blijven afzonderlijke instellingen. De regel voor cell overvoltage protection mag dus niet het recovery-label krijgen.

Leg per instelling `label`, `bms_label`, `bms_label_source` en waar nodig `bms_label_profile` vast in de bestaande lokale metadata. Een profiel beschrijft de geverifieerde app/software- en modelfamilie; het is geen garantie dat iedere firmwareversie dezelfde tekst gebruikt. Gebruik het bevestigde label uit het gekozen profiel. Als geen appnaam is bevestigd, toon `BMS label not verified` als secundaire tekst en behoud de leesbare hoofdnaam; verzin geen afkorting. Bij een bevestigde afwijking kan uitsluitend het labelprofiel worden aangepast, zonder de bronkoppeling te veranderen.

Gebruik native HA-controls waar mogelijk. Als een native entityrij geen vrij secundair herkenningslabel ondersteunt, wordt alleen de presentatierij in de bestaande lokale module gemaakt en blijft de bestaande HA-bedieningsroute behouden. Voeg hiervoor geen extra HACS-project, DOM-hack of eigen BMS-schrijfroute toe.

### Gecontroleerde instellingeninventaris

De onderzochte bronbasis bevat 34 instellingen op het bestaande dashboard en drie aanvullende schakelaars in de registercatalogus: **37 instellingen totaal**. Alle 37 krijgen een direct zichtbare rij met de volledige Engelse bronnaam en het bijbehorende secundaire BMS-app/softwarelabel. Daarnaast blijven de 12 bestaande diagnostische en naamplaatvelden zichtbaar. [1][3]

| Group | Source key | English label | BMS sublabel | Unit |
|---|---|---|---|---|
| Basic switches | `charging_switch` | Charging | Charge | — |
| Basic switches | `discharging_switch` | Discharging | Discharge | — |
| Basic switches | `balance_switch` | Balancing | Balance | — |
| Basic settings | `smart_sleep_voltage` | Smart sleep voltage | Vol. Smart Sleep | V |
| Basic settings | `balance_trigger_voltage` | Balance trigger voltage | Balance Trig. Volt. | V |
| Basic settings | `balance_starting_voltage` | Balance starting voltage | Start Balance Volt. | V |
| Basic settings | `max_balance_current` | Maximum balance current | Max Balance Cur. | A |
| Basic settings | `cell_soc100_voltage` | Cell voltage at 100% SoC | SOC-100% Volt. | V |
| Basic settings | `cell_soc0_voltage` | Cell voltage at 0% SoC | SOC-0% Volt. | V |
| Basic settings | `cell_request_charge_voltage` | Charge voltage request | Vol. Cell RCV | V |
| Basic settings | `cell_request_float_voltage` | Float voltage request | Vol. Cell RFV | V |
| Safety thresholds | `cell_voltage_undervoltage_protection` | Cell undervoltage protection | Cell UVP | V |
| Safety thresholds | `cell_voltage_undervoltage_recovery` | Cell undervoltage recovery | Cell UVPR | V |
| Safety thresholds | `cell_voltage_overvoltage_protection` | Cell overvoltage protection | Cell OVP | V |
| Safety thresholds | `cell_voltage_overvoltage_recovery` | Cell overvoltage recovery | Cell OVPR | V |
| Safety thresholds | `power_off_voltage` | Power-off voltage | Power Off Vol. | V |
| Safety thresholds | `max_charge_current` | Maximum charge current | Continued Charge Curr. | A |
| Safety thresholds | `charge_overcurrent_protection_delay` | Charge overcurrent delay | Charge OCP Delay | s |
| Safety thresholds | `charge_overcurrent_protection_recovery_time` | Charge overcurrent recovery time | Charge OCPR Time | s |
| Safety thresholds | `max_discharge_current` | Maximum discharge current | Continued Discharge Curr. | A |
| Safety thresholds | `discharge_overcurrent_protection_delay` | Discharge overcurrent delay | Discharge OCP Delay | s |
| Safety thresholds | `discharge_overcurrent_protection_recovery_time` | Discharge overcurrent recovery time | Discharge OCPR Time | s |
| Safety thresholds | `short_circuit_protection_delay_us` | Short-circuit protection delay | SCP Delay | µs |
| Safety thresholds | `short_circuit_protection_recovery_time` | Short-circuit recovery time | SCPR Time | s |
| Safety thresholds | `discharge_overtemperature_protection` | Discharge overtemperature protection | Discharge OTP | °C |
| Safety thresholds | `discharge_overtemperature_protection_recovery` | Discharge overtemperature recovery | Discharge OTPR | °C |
| Safety thresholds | `charge_overtemperature_protection` | Charge overtemperature protection | Charge OTP | °C |
| Safety thresholds | `charge_overtemperature_protection_recovery` | Charge overtemperature recovery | Charge OTPR | °C |
| Safety thresholds | `charge_undertemperature_protection` | Charge undertemperature protection | Charge UTP | °C |
| Safety thresholds | `charge_undertemperature_protection_recovery` | Charge undertemperature recovery | Charge UTPR | °C |
| Safety thresholds | `power_tube_overtemperature_protection` | MOSFET overtemperature protection | MOS OTP | °C |
| Safety thresholds | `power_tube_overtemperature_protection_recovery` | MOSFET overtemperature recovery | MOS OTPR | °C |
| Safety thresholds | `cell_count` | Cell count | Cell Count | — |
| Safety thresholds | `pack_capacity_setting` | Pack capacity | Battery Capacity | Ah |
| Additional BMS switches | `smart_sleep_switch` | Smart sleep | Smart Sleep On | — |
| Additional BMS switches | `disable_pcl_module_switch` | Disable PCL module | Disable PCL Module | — |
| Additional BMS switches | `timed_stored_data_switch` | Timed stored data | Timed Stored Data | — |

De BMS-sublabels gebruiken het referentieprofiel `jk_pb_app_onvolt_2025_06`, gebaseerd op de oorspronkelijke JK-appschermen in de OnVOLT-handleiding, pagina 6 en 7. De kernlabels worden ook getoond in JK-BMS-MONITOR 2.8.0 in de Gobel-documentatie. De namen uit dit profiel zijn herkenningslabels; de eigen app-/firmwareversie moet bij implementatie aan het passende profiel worden gekoppeld. De eenheid staat bij de waarde en wordt niet dubbel in het sublabel gezet. [12][13]

De drie Additional BMS switches zijn extra ten opzichte van de bestaande Controls-sectie. In passive listening worden deze waarden in de onderzochte versie niet ontvangen; toon de rijen met `Not received · Passive listening`. `Power-off voltage` is de exacte naam van een spanningsinstelling in V en blijft behouden; dit is geen DC-vermogensveld.

| Group | English label | Unit |
|---|---|---|
| Diagnostics | State of health | % |
| Diagnostics | Cycle count | — |
| Diagnostics | Cycle capacity | Ah |
| Diagnostics | Remaining capacity | Ah |
| Diagnostics | Nominal capacity | Ah |
| Diagnostics | Runtime | s |
| Diagnostics | Cells present | — |
| Diagnostics | Alarm bits | — |
| Nameplate | Model | — |
| Nameplate | Hardware version | — |
| Nameplate | Software version | — |
| Nameplate | Serial number | — |

Toon bovendien Mode, Basic writes, Safety writes en Last seen. De instellingengroepen hebben vaste koppen en alle rijen staan open. Niet ontvangen gegevens worden als zodanig gemarkeerd; ontbrekende functies worden niet stilzwijgend OFF. De uiteindelijke implementatie neemt extra ondersteunde instellingen uit nieuwere catalogusversies automatisch mee via metadata.

De compacte kaart gebruikt de referentielabels Charge/Discharge/Balance; de volledige instellingen behouden de catalogusnamen Charging/Discharging/Balancing. Daarmee blijven zowel de herkenbare kaart als de broninstellingen identificeerbaar.

## 7 Vormgeving en thema

### Visuele referentie

De aangewezen [Battery Pack Card-screenshot](https://raw.githubusercontent.com/SvenHamers/battery-pack-card/main/screenshot.png) is de referentie voor accuvorm, informatiegroepering, afgeronde vlakken, subtiele randen en kleuraccenten. De [stacked-variant](https://raw.githubusercontent.com/SvenHamers/battery-pack-card/main/docs/stacked-pack-card.jpg) is de referentie voor de compacte stapeling op Bank.

De onderzochte kaart gebruikt gedeeltelijk HA-themawaarden en gedeeltelijk vaste kleuren/donkere vlakken. Daaruit volgt een aanvullende ontwerpeis: Battery Bank Compact moet álle oppervlakken en tekstkleuren expliciet met het actieve HA-thema laten meebewegen. De visuele referentie is geen bewijs dat de bestaande kaart al aan deze eis voldoet. [4]

### Kleurbetekenis

| Onderdeel | Accentfamilie | Gebruik |
|---|---|---|
| Spanning | Amber, referentie `#ffc107` | Icoon, accentlijn of grafiek |
| Stroom | Blauw, referentie `#42a5f5` | Icoon, accentlijn of grafiek |
| Charge/Discharge ON | Groen, referentie `#4caf50` | BMS-status ON, niet automatisch de actuele stroomrichting |
| Ontlaadrichting | Oranje, referentie `#ff9800` | Eventueel richtingaccent bij Current; tekst DISCHARGING blijft zichtbaar |
| Balance current | Paars, referentie `#ab47bc` | Balanceerstroom in A |
| Cycli/gebruik | Cyaan, referentie `#00bcd4` | Secundair accent |
| Onbekend/offline | Neutraal grijs | Met expliciet tekstlabel |
| Minimumcel | Rood, referentie `#ef5350` | Celrand en MIN-waarde; relatief uiterste, geen alarmclassificatie |
| Maximumcel | Groen, referentie `#4caf50` | Celrand en MAX-waarde; relatief uiterste, geen gezondheidsoordeel |
| Alarm | HA-foutkleur, roodfamilie | Expliciet gelabelde alarmbadge met icoon, onderscheiden van de celrand |

Dit zijn herkenningskleuren, geen verplichting om exact dezelfde hexwaarde voor kleine tekst op ieder thema te gebruiken. Primaire getallen blijven in de normale HA-tekstkleur. In lichte modus moeten vooral amber, cyaan en groen voldoende contrast houden; donkerdere accenten zijn toegestaan.

### Zichtbare legenda op ieder tabblad

Bank, Overview, Capacity en ieder packtabblad eindigen met **Color legend**. Deze staat direct op de pagina, niet in een tooltip of uitklapmenu. Een kleur krijgt betekenis samen met haar context en tekstlabel. Gebruik minimaal:

| Legend item | English explanation |
|---|---|
| MIN · red cell border | Lowest cell voltage in this pack. |
| MAX · green cell border | Highest cell voltage in this pack. |
| Voltage · amber | Voltage measurements; the accent is not an alarm threshold. |
| Current · blue | Current in A; positive means charging, negative means discharging. |
| Balance current · purple | Actual balancing current in A. |
| Capacity / cycles · cyan | Capacity estimates, energy or cycle information, as labeled. |
| ON · green status badge | Reported BMS function or MOSFET state is on. |
| OFF · grey status badge | Reported BMS function or MOSFET state is off. |
| UNKNOWN / stale · grey | The value is not known or is no longer current. |
| Alarm · red labeled badge | An actual reported alarm or a configured alarm condition. |

Voeg de vaste toelichting toe: `MIN and MAX identify relative cell voltages. Alarms have a separate labeled indicator.` Bij gelijke extrema worden alle betreffende cellen gemarkeerd; als alle geldige waarden gelijk zijn, toon MIN = MAX als tekst zonder tegenstrijdige alarmachtige kleurvlakken.

De legenda van Bank bevat daarnaast de bank-SoC-uitleg uit hoofdstuk 3. Capacity heeft aanvullend de volledige Field legend uit hoofdstuk 5. Packdetail bevat de betekenis van Charge, Discharge en Balance en de gebruikte capaciteitsvelden. Legenda's gebruiken dezelfde kleurvariabelen als de daadwerkelijke waarden en passen mee aan licht/donker.

### Thema-contract

- De standaard is **het actieve Home Assistant-thema volgen**. Alleen `prefers-color-scheme` gebruiken is onvoldoende.
- HA expliciet donker met een licht OS blijft donker, en andersom.
- Een themawissel werkt zonder herladen van het dashboard.
- Titels, sectiekoppen, paragrafen, definitielijsten, tabelcellen, waarden, controltekst en secundaire BMS-labels krijgen expliciet de juiste lokale thematekstkleur of erven die binnen de eigen component. Een algemene hostregel voor bijvoorbeeld `h2`, `h3`, `dt` of `p` mag geen zwarte tekst op een donker oppervlak veroorzaken. Scope deze regels tot de eigen component; verander de rest van Home Assistant niet.
- Gebruik semantische HA-tokens waar beschikbaar, met passende fallbacks voor de ondersteunde minimumversie. HA documenteert hiervoor zowel semantische tokens als bestaande themavariabelen. [11]
- Geen verplicht extra thema, `card-mod`, globale CSS-overschrijvingen, externe fonts of CDN-stylesheets.
- De echte dashboardversie heeft geen eigen verplichte licht/donker-schakelaar. Een schakelaar in het ontwerpvoorbeeld is uitsluitend bedoeld om het ontwerp te beoordelen.

Voorgestelde lokale tokenlaag:

| Lokaal token | Bron/fallback |
|---|---|
| `--bbc-background` | HA-pagina-achtergrond, compatibel met `--primary-background-color` |
| `--bbc-surface` | HA-kaartoppervlak, `--ha-card-background`, `--card-background-color` |
| `--bbc-text` | Semantische primaire tekst, fallback `--primary-text-color` |
| `--bbc-text-secondary` | Semantische secundaire tekst, fallback `--secondary-text-color` |
| `--bbc-border` | HA-kaart-/scheidingsrand |
| `--bbc-inset` | Subtiele, thema-afgeleide variant van het kaartoppervlak |
| `--bbc-radius` | HA-kaartafronding, anders 12 px |
| `--bbc-selection` | Actieve HA-selectie/primary color |
| `--bbc-warning` / `--bbc-error` | Semantische HA-statuskleuren met geteste fallbacks |

### Leesbaarheid en bediening

Gebruik tabulaire cijfers voor waarden, consistente decimalen, expliciete eenheden en locale-afhankelijke getalnotatie. Normale tekst streeft naar minimaal 4,5:1 contrast. Informatie wordt niet alleen door kleur overgebracht. Alle navigatie is met toetsenbord bereikbaar, focus blijft zichtbaar en mobiele aanraakdoelen zijn circa 44 px.

Geen voortdurende knipperingen of stroomanimaties. Respecteer verminderde beweging. Het dashboard moet bruikbaar blijven bij 200% zoom. Er is geen horizontale overflow van de pagina; de native tabstrip mag haar eigen ondersteunde gedrag gebruiken.

## 8 Packs en gegevenscontract

### Discovery en levensduur

Gebruik het backend-packregister en de bestaande jkbms2mqtt-discovery. De frontend mag niet op iedere render alle HA-states met een regex doorzoeken.

Maak onderscheid tussen:

- **bekend:** een fysiek pack met een blijvende identiteit en eventueel historie;
- **verwacht:** hoort op dit moment mee te tellen in de bank;
- **actueel:** levert voldoende recente en geldige gegevens;
- **gearchiveerd:** expliciet uit de actieve bank gehaald, historie behouden.

Een tijdelijk offline pack blijft in de tabstrip en overzichten staan. Automatische transportdiscovery mag geen historie verwijderen. De onderzochte passieve implementatie kan een langdurig stil pack uit de actieve discoveryset laten vallen; het nieuwe dashboard heeft daarom een blijvende catalogus nodig naast die transportset. [2]

Een nieuw pack verschijnt na discovery, configuratieregeneratie en dashboardverversing zonder handmatig YAML of entity-ID's toe te voegen. De coding agent moet het concrete HA-verversingsgedrag testen en beschrijven. Onmiddellijke tabaanpassing in een al geopende browser wordt niet ongeverifieerd beloofd.

Een busadres is geen voldoende bewijs van fysieke identiteit. Bij adresmigratie wordt een expliciete koppeling bewaard. Een nieuw fysiek pack op een oud adres krijgt een nieuwe historie-identiteit. Gebruik een betrouwbare serienummerbron indien beschikbaar, anders een blijvende configuratie-ID. Nooit op basis van ongeveer dezelfde SoC of spanning automatisch historie samenvoegen.

Dit geldt voor zowel de eigen capaciteitsopslag als de native HA-historie. Een nieuwe `pack_id` scheidt niet vanzelf de Recorder-historie van een bestaande `sensor.bms_<adres>_*`. Het migratiepad moet daarom ook MQTT-unique-ID's, HA-entitykoppelingen en eventuele statistieken behandelen. Voor een vervangend pack begint een nieuwe historische bronbinding; de oude blijft bij het gearchiveerde pack. Gebruik ondersteunde migratie-/registrymogelijkheden, geen ongedocumenteerde rechtstreekse SQL-wijzigingen aan HA. Zolang een historische bronbinding niet betrouwbaar is vastgesteld, toon die historie als niet gekoppeld. Zonder betrouwbare fysieke serienummerbron vereist vervanging op hetzelfde adres een expliciete registratiehandeling; automatische herkenning wordt niet beloofd.

### Voorgesteld manifest

Onderstaand schema is een nieuw ontwerpcontract, niet een bewering dat het al in jkbms2mqtt bestaat. De exacte opslagvorm mag aansluiten op de repository.

```yaml
schema_version: 1
dashboard:
  title: Battery Bank Compact
  slug: battery-bank-compact
packs:
  - pack_id: p001
    name: Pack 01
    bus_address: 0
    role: master
    expected: true
    archived: false
    cell_count: 16
    nominal:
      capacity_ah: 314
      voltage_v: 51.2
      source: installation_config
    route: /battery-bank-compact/pack-p001
    entities:
      voltage: sensor.bms_0_total_voltage
      current: sensor.bms_0_total_current
      # DC power may be used internally by the backend, but has no UI field.
      soc: sensor.bms_0_state_of_charge
      soh_reported: sensor.bms_0_state_of_health
      last_seen: sensor.bms_0_last_seen
    capabilities:
      cell_voltages: true
      wire_resistance: true
      charge_phase: false
```

De generator vult de volledige mapping in vanuit de centrale entitycatalogus. Standaard entity-ID's zijn slechts de standaard: hernoemde entities moeten via registrykoppeling of een expliciete override werken. Gebruik nooit de zichtbare packnaam als technische sleutel. Instellingenmetadata bevat de readonly-entity, eventuele control-entity, eenheid, minimum, maximum, stapgrootte, type, schrijftier en ondersteuning.

### Beschikbaarheid en actualiteit

Ieder belangrijk veld heeft een waarde, een bron en een tijd/kwaliteit. `unknown`, `unavailable`, ontbrekend en verouderd worden niet met nul vervangen.

Gebruik één samenhangend actualiteitsbeleid in backend en frontend. Availability van de bron is onmiddellijk leidend voor bruikbaarheid van actuele gegevens; de frontend verlengt een door de backend verlopen meting niet. In passive listening betekent een packavailability `offline` doorgaans `No recent bus data`, met de leeftijd erbij. Alleen een tijdsgrens bewijst geen fysieke onbereikbaarheid. De huidige passieve configuratie heeft standaard een `stale_after_s` van 15 seconden; stem de UI op de daadwerkelijk ingestelde bronconfiguratie af. [2]

Leid daarnaast de verwachte volledige realtimecyclus T af uit de bronconfiguratie of een gecontroleerde observatie, per pack indien nodig. Leg die waarde vast. Een configureerbare extra stiltefase mag `Not seen for a long time` heten, bijvoorbeeld na `max(300 seconden, 10 × T)`, maar maakt de meetwaarde niet opnieuw geldig. Deze grenzen zijn UI-/datakwaliteitsinstellingen, geen accu-grenswaarden.

Voor energie-integratie geldt een afzonderlijke striktere maximale sampleafstand, standaard `3 × T`; een interval daarboven is een meetgat. De gekozen T en grenzen staan in het meetprofiel. Zonder voldoende onderbouwing van T wordt nog geen betrouwbare capaciteitsrun geaccepteerd.

Belangrijke regels:

- Een nog verbonden bridge maakt niet automatisch alle packs actueel.
- Een ontbrekende cel kan de celanalyse onvolledig maken terwijl actuele stroom en spanning nog bruikbaar zijn. Volledigheid wordt ook per grootheid bepaald.
- Oude meetwaarden mogen gedimd met hun leeftijd zichtbaar blijven, maar tellen niet mee als actuele waarden.
- De UI werkt tijdlabels ook bij wanneer er juist géén nieuwe metingen binnenkomen.
- Een oud geldig capaciteitsresultaat blijft zichtbaar met zijn meetdatum, ook wanneer het pack vandaag offline is.

## 9 Bankberekeningen

De volgende formules gelden voor de beoogde parallelle packbank. Een andere elektrische topologie vereist een expliciet ander aggregatieprofiel.

| Grootheid | Regel |
|---|---|
| Stroom | Som van actuele packstromen |
| Energiegebruik | Som van pack-kWh over hetzelfde tijdvenster en dezelfde DC-meetgrens; dekking expliciet |
| Spanning | Expliciete busspanningssensor, anders mediaan van packspanningen met dat label |
| Nominale energie | Som van `nominale Ah × nominale V / 1000` |
| Bank-SoC | `som(SoC_i × nominale_energie_i) / som(nominale_energie_i)` |
| SoC-spreiding | Hoogste min laagste actuele SoC, in procentpunten |
| Grootste celspreiding | Maximum van de spreiding binnen ieder afzonderlijk pack |
| Hoogste packtemperatuur | Maximum van geldige externe packprobes; MOSFET apart benoemen |

Negatieve stroom betekent in de onderzochte jkbms2mqtt-data ontladen. Normaliseer een afwijkende bron één keer in de backend en houd labels, pijlen, kleuren, grafieken en integralen daarna consistent. Een eventueel intern vermogenssignaal volgt hetzelfde teken, maar wordt niet zichtbaar gemaakt. [3]

Volledige totalen vergen actuele gegevens van alle **verwachte** packs voor die grootheid. Bij ontbrekende data is het complete totaal onbekend. Een gemeten subtotaal mag daarnaast zichtbaar zijn, met bijvoorbeeld `5/6 packs`. Een offline pack mag niet stil uit de noemer verdwijnen.

De nominale referentie komt bij voorkeur uit vastgelegde packmetadata. BMS-geconfigureerde capaciteit blijft afzonderlijk zichtbaar. Een verschil tussen beide wordt benoemd; het dashboard corrigeert of overschrijft de BMS niet. Ontbrekende nominale metadata geeft geen stilzwijgende gelijke weging.

Bij gemengde stroomrichtingen wordt dit benoemd, ook als de netto bankstroom bijna nul is. Gebruik een expliciete kleine presentatiedrempel voor de tekst Idle; pas die drempel niet ongemerkt toe op de energieboekhouding.

Rekenvoorbeeld voor de illustratie: `314 Ah × 51,2 V = 16,0768 kWh` nominaal per pack; zes identieke packs samen `96,4608 kWh`. Dat is geen gemeten bruikbare capaciteit en geen belofte over AC-energie na omvormerverliezen.

## 10 Capaciteitsberekening en opslag

### Plaats van de berekening

De berekening draait in de bestaande jkbms2mqtt-backend, ook als HA of een browser het dashboard niet toont. Zij gebruikt samenhangende realtimeframes van stroom, spanning en SoC. Geen berekening uit toevallige losse browserupdates.

**Voorstel voor opslag:** een kleine SQLite-database via de Python-standaardbibliotheek in de bestaande persistente add-onopslag. Dit is geen nieuwe databaseserver of extra installatie. Bewaar tellerstanden, kwaliteitssegmenten, dagtotalen, capaciteitsruns en de packidentiteit. Een bestaande gelijkwaardige duurzame opslagvoorziening in het project mag worden hergebruikt.

De database heeft een schemaversie, transacties, een back-up-/migratiepad en gedocumenteerde retentie. Capaciteitsresultaten en maand-/dagtotalen blijven bewaard tot expliciete archivering/verwijdering. Bewaar geen onbeperkte kopie van ieder ruwe frame uitsluitend voor de UI. Een crash verliest hoogstens het gedocumenteerde checkpointinterval; herstel mag geen dubbeltelling of fictieve energie veroorzaken.

Voor het rollende 24-uursvenster is fijnere opslag nodig dan dagtotalen. Bewaar bijvoorbeeld de laatste 48 uur in minuutvensters met geladen/ontladen energie, Ah en dekking. Presenteer de laatste 24 uur tot de laatste voltooide minuut, met de werkelijke eindtijd. Tijdstempels worden in UTC opgeslagen en in de ingestelde HA-tijdzone weergegeven; kalenderdagtotalen houden rekening met dagen van 23 of 25 uur bij een zomertijdwissel.

Publiceer compacte samenvattingen en een begrensde recente resultatenlijst via de bestaande MQTT/HA-route. Grote resultaatarrays mogen niet bij elke stroomupdate opnieuw in Recorder belanden. Scheid snel veranderende actuele sensoren van zelden veranderende resultatenmetadata.

### Bewaarbeleid en optionele historische import

Bewaar minuutaggregaten minimaal 48 uur; dag- en maandtotalen, cumulatieve integralen, geaccepteerde en afgewezen trajecten inclusief meetomstandigheden, profiel, identiteit, dekking en configuratiehistorie onbeperkt tot expliciete verwijdering. Archivering van een pack bewaart de historie. HA Recorder-retentie bepaalt alleen de beschikbare native detailgrafieken, niet de eigen capaciteits- en gebruikshistorie. Maak back-up en herstel van de lokale opslag onderdeel van de bestaande add-onprocedure.

Lever een optionele eenmalige, herhaalbare import van bestaande HA Recorder-historie via ondersteunde HA-interfaces. Geen directe databasewijzigingen. Eerst een dry-run met gekozen packidentiteit, entitymapping, periode, bronresolutie, dekking, overlap en verwachte aantallen geldige/afgewezen trajecten; pas na expliciete bevestiging opslaan. Alleen voldoende fijnmazige, tijdmatig samenhangende V/I/SoC-data met aantoonbare fysieke identiteit en compatibel meetprofiel mogen capaciteitstrajecten opleveren. Pas dezelfde kwaliteitsregels toe als bij live monitoring; uurgemiddelden of ontbrekende samples mogen niet worden voorgesteld als volledige realtimeframes. Geaggregeerde energiegegevens mogen afzonderlijk als gebruik worden geïmporteerd indien meetgrens, periode, identiteit en tellersemantiek betrouwbaar zijn; daaruit volgt niet automatisch een capaciteitsresultaat.

Bewaar bron, importdatum, oorspronkelijke tijdstempels, profiel en datadekking. Import is transactioneel, idempotent en ontdubbelt overlappende intervallen met bestaande live-opslag; geen dubbeltelling van energie of trajecten. Bij conflicten wint de betrouwbare bestaande live-registratie; rapporteer uitgesloten intervallen. Import mag geen BMS-instellingen wijzigen, geen live monitoring onderbreken en geen niet-beschikbare historie reconstrueren. Bij onvoldoende brondata blijft de oorspronkelijke monitoringstart zichtbaar. Geen nieuwe externe runtimeafhankelijkheden.

### Gemeten gebruik

Voor negatieve stroom bij ontladen:

```text
ontladen_Ah = integraal(max(-I, 0) × dt) / 3600
geladen_Ah = integraal(max( I, 0) × dt) / 3600
ontladen_kWh = integraal(max(-V × I, 0) × dt) / 3 600 000
geladen_kWh = integraal(max( V × I, 0) × dt) / 3 600 000
```

`dt` staat in seconden. Gebruik de gevalideerde signed-powerwaarde uit hetzelfde frame of het product V × I, met vastgelegde herkomst. Gebruik een geschikte trapeziumintegratie; splits intervallen bij een tekenwisseling zodat laden en ontladen niet tegen elkaar wegvallen.

Dubbele en niet-oplopende tijdstempels tellen niet opnieuw mee. Geen extrapolatie over meetgaten, bronwissels of herstarts. Bewaar de gemeten deelenergie en de ontbrekende dekking. Een meetgat is geen nulverbruik.

Ook een korte herstart onder de maximale sampleafstand maakt een capaciteitsrun onvolledig wanneer het interval over die herstart niet betrouwbaar is geregistreerd. De kwaliteitscontrole mag dit niet alsnog accepteren enkel omdat de klokafstand kleiner dan `3 × T` is. Volledig en aantoonbaar herstelde samples mogen volgens een geteste herstelregel worden meegenomen.

Kalibratie van een stroomoffset gebeurt alleen expliciet en wordt vastgelegd. Een visuele rustdrempel mag kleine stromen niet uit de integratie verwijderen. Tellerresets van de BMS resetten de eigen duurzame integralen niet.

Optioneel berekende equivalente volledige cycli krijgen het label `EFC since monitoring` en de vaste definitie `ontladen Ah sinds monitoring / nominale Ah`. Toon dit naast, niet in plaats van, de door de BMS gerapporteerde cycli. De betekenis van de BMS-teller voor cumulatieve cycle capacity moet eerst geverifieerd worden voordat deze als basis wordt gebruikt.

### Automatische capaciteitsinschatting

De Marstek-monitor gebruikt DC-energie en SoC-trajecten om capaciteit te benaderen. Battery Bank Compact neemt het principe en de begrijpelijke presentatie over, met een eigen expliciet versieerbaar algoritme voor deze JK-BMS-data. [5]

**Voorgesteld profiel `soc_dc_estimate_v1`:**

1. Observeer natuurlijke laad-/ontlaadtrajecten. Het dashboard start geen geforceerde ontlaadtest en wijzigt geen laadgrenzen.
2. Een kandidaat begint op een betrouwbaar hoog SoC-punt van ten minste 95% en bereikt ten hoogste 15%; de totale daling is minimaal 80 procentpunten.
3. Bepaal het eindpunt op het bereikte minimum, met de laatste geldige sample van het minimumplateau vóór het herladen. Bewaar dit als één momentopname van tijd, SoC, cumulatieve geladen/ontladen Ah en kWh en kwaliteitsstatus. Een herstel van 3 procentpunten bevestigt het einde. De daarna geladen energie behoort niet meer tot het afgesloten traject.
4. Integreer geladen en ontladen energie afzonderlijk tussen start en gekozen eindpunt. Opladen binnen dat interval mag hoogstens 0,5% van de nominale packenergie bedragen; trek dit kleine deel af. Een groter tussentijds laadtraject maakt de kandidaat ongeschikt voor dit profiel.
5. Accepteer geen meetgaten boven de profielgrens, onverklaarde SoC-resets, tijdsprongen of onverenigbare brondata. Sla afgewezen kandidaten met hun reden op.
6. Bereken `geschatte volledige kWh = netto ontladen kWh / (SoC-daling / 100)`. Bewaar ook de werkelijk gemeten energie; die wordt niet door de schatting vervangen.
7. Toon de mediaan van de laatste maximaal drie geldige resultaten van hetzelfde meet-/kalibratieprofiel. Bij één of twee resultaten luidt de status `Provisional · 1/3` of `Provisional · 2/3`. Toon de datum van het laatste meegenomen traject en min/max-spreiding. Na een profielwijziging blijven oudere resultaten beschikbaar met hun eigen profiel; ze worden niet ongemerkt in de nieuwe hoofdwaarde gemengd.
8. Bewaar temperatuur- en belastingskenmerken. Corrigeer niet automatisch voor kou en leid uit een winterse daling niet automatisch een defect af.

Dit zijn voorgestelde softwareselectiecriteria. Zij zijn geen door de accufabrikant gevalideerd capaciteitstestprotocol. De coding agent moet het profiel met herhaalbare gegevens testen en de exacte behandeling van plateaus, omkeringen, herstarts en SoC-sprongen documenteren.

Een SoC-sprongdetector moet normale integerafronding toelaten en uitgesproken sprongen afwijzen wanneer die niet passen bij de geïntegreerde Ah en de tijdsafstand. Maak toleranties configureerbaar, versieer ze en test zowel normaal gekwantiseerde SoC als resetgevallen. Gebruik geen vergelijking die iedere normale stap van 1 procentpunt afwijst.

Als SoC minder vaak wordt bijgewerkt dan stroom en spanning, beoordeel een sprong over het relevante SoC-update-interval. Een verdachte SoC-sprong maakt de kandidaat ongeschikt voor de schatting; daarmee zijn de ontvangen stroom-/spanningsmetingen en hun bruikbare deelenergie niet automatisch ongeldig. Ook de herlaadtolerantie van 0,5% is een configureerbare kwaliteitsregel van het profiel.

Rekenvoorbeeld: van 95% naar 15% met 12,60 kWh netto gemeten ontlading geeft `12,60 / 0,80 = 15,75 kWh` geschatte volledige capaciteit. Ten opzichte van 16,0768 kWh nominaal is dat afgerond **98,0% volgens deze schatting**. De UI noemt dit geen onafhankelijk gemeten SoH.

Zonder geschikt breed ontlaadtraject blijven gebruik, BMS-SoH en nominale capaciteit wel beschikbaar; de schatting krijgt de tekst `No valid run yet`. Er verschijnt geen verzonnen 100%.

### Onafhankelijke capaciteitstests

Als later een apart gevalideerde capaciteitstest beschikbaar komt, wordt die als een andere resultaatsoort opgeslagen met eigen begin/eindcriteria, meetgrens, temperatuur, belasting, datum en methode. Zo'n resultaat mag niet stilzwijgend in dezelfde reeks als de automatische SoC-schatting worden gemengd.

Een fabrieksgarantiegrens, lineaire verouderingslijn of vaste Marstek-referentie hoort niet automatisch bij deze zelfbouwbank en wordt niet overgenomen.

## 11 Instellingen en schrijfbevoegdheid

De huidige code kent permanente alleen-lezen instellingen en bijbehorende control-entities. De schrijftiers en bedrijfsmodus blijven leidend. De bestaande passieve modus is receive-only en staat geen writes toe. [1][3]

Een instelling is alleen bewerkbaar als **alle** voorwaarden waar zijn:

1. De huidige gebruiker mag de betrokken HA-control bedienen.
2. De bridge meldt expliciet active polling met write-ondersteuning.
3. De vereiste basic- of safety-tier is expliciet `on`.
4. Het bedoelde pack en de control-entity zijn beschikbaar en de benodigde gegevens actueel.
5. De invoer voldoet aan de bestaande registervalidatie.

Bij `off`, `unknown`, `unavailable`, ontbrekende tier of passive listening verschijnt de alleen-lezen waarde met de reden. Een onbekende permissiesensor mag niet zowel readonlyrij als controlrij laten verdwijnen.

De frontend stuurt nooit rechtstreeks een MQTT `/set`-bericht. Gebruik uitsluitend de bestaande Home Assistant-control-entities en de bestaande backendvalidatie. Die backend blijft iedere verboden write afwijzen, ook wanneer iemand de UI omzeilt.

Het dashboard zet nooit zelf schrijftiers aan, verandert geen topologie en kiest geen aanbevolen BMS-grenzen. Bestaande bevestiging of validatie voor veiligheidsinstellingen blijft behouden. Iedere wijziging toont het teruggelezen resultaat of de fout; alleen een verzonden opdracht is geen bewijs dat de BMS deze heeft toegepast.

## 12 Technische opbouw en onderhoud

### Verantwoordelijkheden

| Laag | Verantwoordelijkheid |
|---|---|
| Bestaande jkbms2mqtt-bronlaag | Frames, protocol, identity, availability en bestaande writecontroles |
| Backend-uitbreiding | Blijvende packcatalogus, gebruiksintegralen en capaciteitsresultaten |
| Dashboardgenerator | Native views, volgorde, expliciete mappings, instellingen en resources |
| Eén lokale JS-module | Accupresentatie, capaciteitspresentatie, thema-aanpassing en beperkte navigatie-/historieadapter |
| Native Home Assistant | Tabstrip, gewone historie, Entities-controls, Recorder en toegangsmodel |

Voorgestelde kaartnaam: `custom:battery-bank-compact-card`, met renderstanden voor bank, pack, capaciteit en eventueel de kleine historieadapter. Eén module mag meerdere kleine custom elements registreren als dat de code duidelijker maakt. Eén bestand voor distributie betekent niet dat de broncode één groot ongestructureerd bestand moet zijn.

### Dependencybudget

Verplicht aanwezig: Home Assistant, de bestaande MQTT-route en jkbms2mqtt. Voor de basisversie:

- nul extra verplichte HACS-kaarten;
- geen verplichte Mushroom, stack-in-card, entity-progress-card, card-mod of auto-entities;
- geen verplichte ApexCharts, Plotly, Grafana of InfluxDB;
- geen cloud- of CDN-aanvragen tijdens het gebruik;
- geen verplicht los frontendframework voor deze kleine kaart;
- geen private HA-importpaden, DOM-scraping of shadow-DOM-hacks.

De bestaande dashboardgenerator gebruikt al enkele externe kaarten. De nieuwe generator mag die afhankelijkheden niet per ongeluk meenemen. Het oude dashboard kan tijdens invoering naast het nieuwe bestaan; de gebruiker hoeft bestaande kaarten niet te verwijderen om Battery Bank Compact te gebruiken. [1]

Voor de uitstraling kan de coding agent een kleine renderer zelf bouwen of relevante delen van de MIT-gelicentieerde Battery Pack Card selectief en vastgepind overnemen. Bij overname blijven copyright en licentie behouden. De hele upstreamkaart, inclusief niet benodigde editors, automations of extra functies, wordt niet automatisch een nieuwe dependency. [4]

Als later een grafiekfunctie wordt gevraagd die native HA niet redelijk biedt, moet eerst een concrete afweging worden gemaakt tussen één goed onderhouden, vastgepinde grafiekdependency en eigen extra code. De basisopdracht voegt die dependency niet alvast toe.

### Versies en installatie

- Lever de module en de gegenereerde dashboardconfiguratie samen met een expliciete versie.
- Gebruik een versie/hash in de lokale resource-URL voor voorspelbare cacheverversing.
- Pin eventuele builddependencies en gebruik een lockfile. Runtimebestanden worden lokaal meegeleverd.
- Kies en documenteer een ondersteunde HA-minimumversie op basis van werkelijk gebruikte API's en testresultaten. Een oude minimumversie van de add-on is geen bewijs dat nieuwe frontendfuncties daarop werken.
- Test de minimumversie en de actuele stabiele versie; documenteer het resultaat en relevante beperkingen.
- Genereer alleen bestanden die het nieuwe dashboard beheert. Overschrijf geen handmatig dashboard of algemene HA-configuratie zonder een gerichte, controleerbare wijziging.
- Schrijf nieuwe bestanden atomisch en behoud een rollback naar de vorige resource/configuratieversie.
- Documenteer hoe de bestaande en nieuwe dashboardvariant gekozen worden. Een eerste installatie mag een eenmalige HA-configuratiestap hebben; gewone packdiscovery vraagt daarna geen handwerk.
- Geen automatische downstream-updates zonder review van de wijziging. Een kleine lokale component beperkt afhankelijkheden, maar blijft eigen onderhoud vereisen bij relevante HA-veranderingen.

### Performance en opslag

- De Bank-pagina haalt uitsluitend actuele waarden en kleine samenvattingen op.
- Alleen de actieve detailview laadt zware historie; subscriptions worden bij verlaten opgeruimd.
- Herteken alleen wanneer relevante entities, het thema of de lokale weergavetoestand veranderen.
- Een update van een niet-gerelateerde lamp mag niet alle celkaarten opnieuw opbouwen.
- Wijzig de globale Recorder-retentie of uitsluitingen niet stilzwijgend. Meld wanneer gewenste historie ontbreekt.
- Houd bruto DC-energie en eventuele AC-/Victron-gegevens gescheiden. Geen verliesberekening zonder twee expliciete en tijdmatig passende meetgrenzen.
- Geen nieuwe notificatieautomatiseringen in de basis; presenteer bestaande alarmen en ontbrekende data in het dashboard.

## 13 Acceptatiecriteria

De coding agent levert een korte uitkomst per criterium en bewijs voor de risicovolle reken- en lifecyclegevallen. Vermijd tests die alleen dezelfde implementatie in andere woorden herhalen.

| ID | Te bewijzen gedrag |
|---|---|
| NAV-01 | Bank, Overview en Capacity staan altijd als eerste drie tabs in de juiste volgorde |
| NAV-02 | Voor elk bekend niet-gearchiveerd pack bestaat één zichtbaar detailtabblad |
| NAV-03 | Klikken op hetzelfde pack op alle drie overzichtstabs opent exact dezelfde detailroute |
| NAV-04 | Deep link, herladen, browser terug en naamswijziging behouden de juiste packidentiteit |
| DISC-01 | 0, 1, 6 en meer packs werken; nieuw pack verschijnt zonder handmatig YAML |
| DISC-02 | BMS_0 werkt en wordt niet naar BMS_1 omgenummerd |
| DISC-03 | Offline pack houdt zijn tab, naam en historie; complete banktotalen melden onvolledigheid |
| DISC-04 | Adresmigratie en fysieke vervanging behouden de juiste scheiding in capaciteit én HA Recorder/statistieken; onbekende bronbinding wordt niet als juiste historie getoond |
| DATA-01 | Ontbrekende/verouderde waarden verschijnen nooit als 0, gezond of actueel |
| DATA-02 | Verwachte packs verdwijnen niet uit de noemer van totalen; subtotaal is expliciet |
| DATA-03 | Teken van stroom, gewogen SoC, spanning, energie en celspreiding volgen de formules; weging staat uitgelegd in de legenda |
| DATA-04 | Variabele celaantallen, gelijke extrema en ontbrekende celmetingen renderen correct |
| VIS-01 | Bankcompact, Overview en packdetail delen aantoonbaar dezelfde vormtaal |
| VIS-02 | HA licht, donker en een aangepast thema werken; HA-keuze wint van afwijkende OS-keuze |
| VIS-03 | Themawissel werkt live; amber/cyaan/soctekst behouden leesbaar contrast |
| VIS-04 | 360 px mobiel, tablet en 1440 px desktop hebben geen horizontale paginaoverflow |
| VIS-05 | Toetsenbord, focus, 200% zoom en verminderde beweging zijn bruikbaar |
| VIS-06 | Alle dashboard-eigen teksten zijn Engels; native HA-componenten zijn in Engels gevalideerd met profieltaal English, zonder private localehack |
| VIS-07 | Ieder tabblad eindigt met een zichtbare Color legend; rode MIN en groene MAX zijn herkenbaar met tekst en afzonderlijk van alarmbadges |
| VIS-08 | Titels, sectiekoppen, gewone tekst, waarden en BMS-sublabels blijven leesbaar in geforceerd licht, geforceerd donker en HA-volgmodus; afwijkende host- of OS-kleuren lekken niet in de component |
| UI-01 | Geen zichtbare DC W/kW-tegel, tooltip of grafiek; DC-stroom in A en energie in kWh, met V/Ah waar passend |
| UI-02 | Charge, Discharge en Balance gebruiken ON/OFF/UNKNOWN met de juiste bronsemantiek; een onbekende waarde wordt geen OFF |
| HIST-01 | Stroom en spanning zijn afzonderlijk leesbaar en gebruiken hetzelfde tijdvenster |
| HIST-02 | Geen history-kaart overschrijdt de ondersteunde entitylimiet; aggregatie is duidelijk en een exacte resolutie wordt alleen getoond wanneer deze bekend is |
| CAP-01 | Bekende synthetische V/I-trajecten leveren juiste geladen/ontladen Ah en kWh, ook bij tekenwisseling |
| CAP-02 | Dubbele samples, tijdsprongen, meetgaten, herstarts en tellerresets leiden niet tot dubbeltelling |
| CAP-03 | Het voorbeeld 12,60 kWh over 80 procentpunten levert 15,75 kWh schatting |
| CAP-04 | Geen geldig breed traject geeft geen fictieve capaciteit of standaard 100% |
| CAP-05 | Plateaus, korte laadpulsen, echte omkeringen en SoC-resets volgen het versieerbare profiel |
| CAP-06 | Monitoring loopt zonder geopende browser; opslag en resultaatidentiteit overleven herstart |
| CAP-07 | BMS-SoH, nominale capaciteit, gemeten energie en geschatte capaciteit blijven onderscheidbaar |
| CAP-08 | Capacity toont bovenaan een bankaggregatie met som van schattingen, nominale kWh, ratio, aantal bijdragen, status en volledig datumbereik |
| CAP-09 | Een ontbrekende schatting geeft Incomplete en geen volledig banktotaal; een getoond subtotaal gebruikt dezelfde subset voor teller en noemer |
| CAP-10 | Onder Capacity staat een zichtbare Field legend die ieder getoond capaciteitsveld verklaart |
| CAP-11 | Lifetime is standaard; 30 days, 90 days en 1 year filteren echte historische punten zonder de actuele hoofdschatting te wijzigen |
| CAP-12 | Bank en pack tonen monitoringstart, eerste vergelijkbare schatting, lifetime-verandering, cumulatieve kWh, EFC, totale trajecten en jaarlijkse ontwikkeling met expliciete dekking |
| CAP-13 | Toevoeging, vervanging, verwijdering en profielwijziging segmenteren de banktrend; offline status alleen verandert het segment niet |
| CAP-14 | Alle trajectresultaten, dag-/maandtotalen en configuratiehistorie blijven na herstart, archivering en Recorder-purge raadpleegbaar |
| CAP-15 | Optionele HA-import heeft dry-run, bevestiging, herkomst, kwaliteitscontrole, transactionele opslag en idempotente overlapafhandeling; ongeschikte data levert geen fictieve capaciteit |
| SET-01 | Dekkingslijst toont dat alle bestaande instellingen en relevante diagnostiek aanwezig zijn |
| SET-02 | Passive listening is volledig readonly, ook wanneer een control-entity bestaat |
| SET-03 | Onbekende/onbeschikbare tier toont readonlyfallback; geen verdwenen instelling |
| SET-04 | Een write loopt alleen via bestaande controls; backend weigert verboden en ongeldige opdrachten |
| SET-05 | Alle geïnventariseerde BMS-instellingen en diagnostiek staan direct op de packpagina; geen dropdown, accordion of Show advanced nodig |
| SET-06 | Alle instellingen en diagnostiek staan op mobiel, tablet en desktop in één verticale lijst; groepen worden nooit naast elkaar gezet |
| SET-07 | Iedere instellingenrij toont een leesbare hoofdnaam en een zichtbaar subtieler BMS-herkenningslabel, gekoppeld via de vaste Source key; OVP en OVPR en vergelijkbare protection/recovery-paren blijven correct onderscheiden |
| SET-08 | BMS-sublabels zijn herleidbaar tot een geverifieerd app/softwareprofiel; onbekende apptekst wordt expliciet gemarkeerd; beide labelniveaus halen minimaal 4,5:1 contrast en blijven leesbaar bij 200% zoom |
| OPS-01 | Nieuwe variant werkt zonder extra HACS-kaarten, CDN, Grafana of externe databaseserver |
| OPS-02 | Upgrade, resourcecache, schemamigratie en rollback zijn gedocumenteerd en gericht geverifieerd |

Voor visuele oplevering levert de coding agent echte screenshots uit Home Assistant: Bank, Overview, Capacity en een packdetail, elk in licht en donker. Minimaal één mobiele opname en één opname met een offline pack. Het klikbare ontwerp bij deze specificatie gebruikt fictieve data en vervangt deze integratiecontrole niet.

## 14 Aanpak voor de coding agent

### Bouwvolgorde

1. Lees de huidige repository en haar instructies. Controleer de actuele entitycatalogus, dashboardgenerator, passive-listening-code en bestaande tests tegen de bronbasis hieronder.
2. Maak de packcatalogus en de mapping expliciet. Regel stabiele identiteit, verwacht/offline/gearchiveerd en correcte BMS_0-ondersteuning.
3. Bouw één gedeelde packrenderer met themaondersteuning. Realiseer Bank, Overview en navigatie naar zichtbare detailviews.
4. Voeg native historie en volledige instellingenweergave toe; verifieer readonlyfallback en bestaande writegrenzen.
5. Bouw duurzame gebruiksintegratie en het expliciete capaciteitsprofiel; voeg Capacity en de detailanalyse toe. Lever alle gevraagde tabbladen, niet alleen een leeg Capacity-skelet.
6. Verifieer de acceptatiecriteria, lever HA-screenshots, installatie-/upgrade-instructies en een beknopte lijst resterende beperkingen.

### Opdrachttekst om mee te geven

> Implementeer Battery Bank Compact volgens deze specificatie in de bestaande jkbms2mqtt-codebasis. Behoud de native Home Assistant-tabstructuur met Bank, Overview, Capacity en één zichtbaar tabblad per bekend pack. Maak alle dashboardteksten Engels. Toon DC-stroom in A en energie in kWh; voeg geen dubbele DC-vermogensvelden toe. Gebruik Charge/Discharge/Balance ON/OFF met de vastgelegde bronsemantiek. Gebruik de Battery Pack Card als visuele referentie, met echte HA-themaondersteuning, rode MIN en groene MAX en een zichtbare legenda onder ieder tabblad. Toon bovenaan Capacity de bankaggregatie en onderaan de veldlegenda. Bouw een kleine lokaal meegeleverde visualisatielaag en hergebruik native HA-kaarten voor gewone historie en instellingen. Houd het dependencybudget uit hoofdstuk 12 aan. Voer duurzame gebruiks- en capaciteitsberekeningen in de backend uit, met expliciete herkomst en kwaliteitsstatus. Bewaar offline packs en stabiele fysieke identiteit. Realiseer Lifetime als standaard voor bank- en packcapaciteit, periodefilters, cumulatieve gebruiksvelden, jaarlijkse ontwikkeling, vergelijkbare configuratiesegmenten en optionele gecontroleerde HA-historie-import volgens hoofdstukken 5 en 10. Toon alle BMS-instellingen en diagnostiek direct in één verticale kolom, zonder dropdown of accordion. Geef iedere instelling een leesbare Engelse hoofdnaam met daaronder een subtieler, geverifieerd BMS-app/softwarelabel via dezelfde vaste Source key. Zorg dat alle koppen, tekst en sublabels expliciet de actieve themakleuren volgen en leesbaar blijven in donker. Behoud bestaande backend-writecontroles; passive listening blijft readonly. Maak geen nieuwe laadstrategie of BMS-grenzen. Lever code, benodigde migratie, documentatie, gerichte verificatie en echte licht/donker-screenshots. Benoem afwijkingen van deze specificatie met reden en praktisch gevolg.

## 15 Bronbasis en gecontroleerde referenties

Onderzocht op 1 december 2026. De eigen ontwerpeisen in dit document zijn voorstellen voor de nieuwe implementatie; bronverwijzingen onderbouwen de bestaande mogelijkheden en de gekozen inspiratie. De coding agent controleert opnieuw de daadwerkelijk uit te bouwen checkout.

1. **jkbms2mqtt-dashboardgenerator**, onderzochte commit `8514eebe999bf1f0401ecc4541cc27cf65b2bbbb`: [dashboard.py](https://github.com/basmeerman/jkbms2mqtt/blob/8514eebe999bf1f0401ecc4541cc27cf65b2bbbb/jkbms2mqtt/src/jkbms2mqtt/dashboard.py). Bestaande kaartafhankelijkheden, entitynaamafleiding, subviews en instellingenrijen.
2. **jkbms2mqtt-discovery en passieve modus**, dezelfde commit: [app.py](https://github.com/basmeerman/jkbms2mqtt/blob/8514eebe999bf1f0401ecc4541cc27cf65b2bbbb/jkbms2mqtt/src/jkbms2mqtt/app.py), [passive_listener.py](https://github.com/basmeerman/jkbms2mqtt/blob/8514eebe999bf1f0401ecc4541cc27cf65b2bbbb/jkbms2mqtt/src/jkbms2mqtt/passive_listener.py) en [packs.py](https://github.com/basmeerman/jkbms2mqtt/blob/8514eebe999bf1f0401ecc4541cc27cf65b2bbbb/jkbms2mqtt/src/jkbms2mqtt/packs.py).
3. **jkbms2mqtt-gegevens en instellingen**, dezelfde commit: [entities.py](https://github.com/basmeerman/jkbms2mqtt/blob/8514eebe999bf1f0401ecc4541cc27cf65b2bbbb/jkbms2mqtt/src/jkbms2mqtt/entities.py), [jk_settings.py](https://github.com/basmeerman/jkbms2mqtt/blob/8514eebe999bf1f0401ecc4541cc27cf65b2bbbb/jkbms2mqtt/src/jkbms2mqtt/protocol/jk_settings.py), [ENTITIES.md](https://github.com/basmeerman/jkbms2mqtt/blob/8514eebe999bf1f0401ecc4541cc27cf65b2bbbb/jkbms2mqtt/docs/ENTITIES.md) en [FIELD_AUDIT.md](https://github.com/basmeerman/jkbms2mqtt/blob/8514eebe999bf1f0401ecc4541cc27cf65b2bbbb/jkbms2mqtt/docs/FIELD_AUDIT.md). Bij verschil tussen oudere documentatie en actuele code geldt de geverifieerde code.
4. **Sven Hamers Battery Pack Card**, onderzochte commit `70ed2bd8647aad4acc519118b290a2ca5da7b046`: [project](https://github.com/SvenHamers/battery-pack-card), [packrenderer](https://github.com/SvenHamers/battery-pack-card/blob/70ed2bd8647aad4acc519118b290a2ca5da7b046/battery-pack-card.js), [stackedrenderer](https://github.com/SvenHamers/battery-pack-card/blob/70ed2bd8647aad4acc519118b290a2ca5da7b046/battery-stacked-pack-card.js), [MIT-licentie](https://github.com/SvenHamers/battery-pack-card/blob/70ed2bd8647aad4acc519118b290a2ca5da7b046/LICENSE).
5. **Marstek Capacity Monitor**: [werking](https://github.com/satscan1/marstek-capacity-monitor/blob/main/docs/03-how-it-works.md) en [dashboardgalerij](https://github.com/satscan1/marstek-capacity-monitor/blob/main/docs/06-dashboard-gallery.md). Inspiratie voor capaciteitsvergelijking, herkomst en meetkwaliteit; geen bewijs van compatibiliteit met JK-BMS.
6. **Victron VRM Advanced dashboard**: [officiële handleiding](https://www.victronenergy.com/media/pg/VRM_Portal_manual/en/advanced-dashboard---analyse-the-data-of-an-installation.html).
7. **Home Assistant views**: [officiële documentatie](https://www.home-assistant.io/dashboards/views/).
8. **Home Assistant actions**: [officiële documentatie](https://www.home-assistant.io/dashboards/actions/).
9. **Home Assistant custom cards en card helpers**: [officiële ontwikkelaarsdocumentatie](https://contributors.home-assistant.io/frontend/custom-ui/card/).
10. **Home Assistant history graph**: [officiële documentatie](https://www.home-assistant.io/dashboards/history-graph/).
11. **Home Assistant theming**: [thematokens](https://contributors.home-assistant.io/frontend/architecture/theming/) en [frontend-integratie](https://www.home-assistant.io/integrations/frontend/).
12. **JK BMS-appinstellingnamen en schakelaars:** [OnVOLT BMS JK Smart Inverter-handleiding](https://onvolt.pl/wp-content/uploads/2025/06/BMS-JK-Inverter-EN-manual.pdf), oorspronkelijke appschermen op pagina 6 (Settings) en 7 (Control); referentieprofiel `jk_pb_app_onvolt_2025_06`. Alleen de veldnamen en herkenning worden overgenomen, niet de voorbeeldwaarden.
13. **JK BMS-pc-softwarelabels:** [Gobel JK BMS Parameter Specification, 11 maart 2025](https://www.gobelpower.com/download/files/JKBMS-Settings-314Ah.pdf), naam-/betekenistabel op pagina 1 en JK-BMS-MONITOR 2.8.0 op pagina 3.
