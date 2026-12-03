# Tilbudsimport V2 for gjeldende Database V1

Leveransen bruker connect()-skjemaet i tilbudsjeger_database_v1.py. Importmodulen har versjon 2. Databasens user_version er fortsatt 1, og de ni eksisterende tabellene er uendret. Tidligere moduler, arbeidsflyter og offers.sqlite3 er bevart.

## Bekreftede lokale resultater

Alle **114 tester bestod** med Python 3.12. Dette omfatter 35 importtester, to nye integrasjonstester og de 77 testene for database, backup, R2 og tokenoppsett.

Hele candidate_fixture_20261202.json er importert til en ny, midlertidig database.

| Innhold | Antall |
| --- | ---: |
| Behandlede rader | 394 |
| Opprinnelige vision-oppføringer | 320 |
| API-oppføringer | 147 |
| Bevarte råkilder | 530 |
| Produkter | 73 |
| Lagrede prisobservasjoner | 73 |
| Kampanjekandidater | 54 |
| Kampanjer med dokumentert periode i campaigns | 0 |
| Kampanjekandidater med ukjent periode til vurdering | 54 |
| Råkilder med uavklarte vurderinger | 345 |
| Uavklarte vurderingsgrunner | 1 378 |

Råkildene er én hel kandidatfil, 147 API-oppføringer, 62 sider og 320 vision-oppføringer. Gjentatt import og gjenåpning gir samme innhold og samme første innlesningstid. Alle de ni tabellenes rader ble sammenlignet før og etter sikkerhetskopiering, gjenoppretting og ny import.

En frakoblet R2-minnemodell testet hele kandidatfilen gjennom publisering og gjenoppretting. En syntetisk, etterfølgende tilbudsperiode økte antall observasjoner til 74 og råkilder til 534, mens antall produkter forble 73. Gjenoppretting av den første revisjonen ga det opprinnelige datasettet. Dette er en integrasjonstest uten nettverkskall. Den faktiske R2-tilkoblingen er tidligere bekreftet i kjøring 47070354187, dokumentert i R2_KOBLING_VERIFISERT_20261203.md.

## Bevaring og konflikthåndtering

source_records.payload beholder de kanoniske originaldataene. external_key inneholder katalog, opprinnelig nøkkel, kildeadresse, geografisk omfang og SHA-256 av payload. captured_at og observed_at angir faktisk første innlesningstid i UTC. De utgir seg ikke for å være tidspunktet da den opprinnelige kundeavisen ble hentet.

Produktidentitet skiller navn, merke, variant, normalisert pakke, prisgrunnlag, medlemsvilkår og geografisk omfang. Kategori inngår ikke i identiteten. Historiske produkt-ID-er og manuelle kategoriendringer bevares ved gjentatt import.

Skjemaets observasjonsnøkkel omfatter ikke førpris. Ved lik pris og ulike førpriser bevares den opprinnelige databaseraden og begge råpåstandene med kildehenvisninger. Alle berørte kilder merkes for vurdering. Importen overskriver ingen førpris for å skjule uenigheten.

Det gjeldende skjemaet krever gyldighetsdatoer for campaigns. Kandidatfilens 54 kampanjer har ingen dokumentert kampanjeperiode. De er derfor bevart i rådata og vurderingskøen. Ingen dato er hentet fra et annet tilbud eller fylt ut med en plassholder. Rapporten skiller kampanjekandidater fra daterte databaserader. En kampanjerad med egne, entydige kalenderdatoer kan lagres i campaigns.

Den tidligere klargjøringsfunksjonens duplikatnøkkel omfattet ikke alle råfelter. V2 beholder fullstendig ulike rader som ellers kunne blitt fjernet, blant annet ulike kampanjeperioder eller varianter på samme side. Fullstendig like rader kan fortsatt samles. API-matching og øvrige kvalifikasjonskrav er beholdt.

## Historikk og transaksjoner

Historikk sammenligner bare samme produkt, geografiske omfang, valuta, prisgrunnlag, medlemsstatus og betingelser. Perioden må være avsluttet før den nåværende perioden starter. Overlapp og uavklarte vurderinger blokkerer sammenligningen. Både den obligatoriske primærkilden og øvrige kildehenvisninger kontrolleres. Bare statusen resolved regnes som avklart. Ugyldige kalenderdatoer, nullpriser og verdier som ikke er hele øre utelates fra historikk.

Kildenøkler og egne transaksjoner beskyttes med BEGIN IMMEDIATE. En pågående transaksjon hos kalleren beholdes ved suksess og feil. Egne transaksjoner avsluttes med eksplisitt SQL slik at også autocommit=True gir varig lagring eller full tilbakerulling. Midlertidige tabeller, visninger eller triggere som kan endre de validerte applikasjonstabellene avvises. Importen krever både fremmednøkler og riktig konkret skjemafingeravtrykk.

## Bruk og videre arbeid

Den nye manuelle arbeidsflyten heter **Test tilbudsimport V2 og sikkerhetskopiering**, i test-database-import-v2.yml. Den kjører de 114 testene og kandidatimporten uten e-post, betalte AI-kall eller bruk av Cloudflare-nøkler.

CLI-demonstrasjonen kjøres slik og oppretter bare en midlertidig database.

```sh
python tilbudsjeger_database_import_v2.py candidate_fixture_20261202.json
```

Dette er kompatibilitet, bevaring og isolert integrasjon. Produksjonsimport, ny tidsplan og e-postutsending er ikke aktivert. Gamle import- og backup V1-arbeidsflyter forventer det tidligere skjemaet og er bevart som historikk. Bruk den nye arbeidsflyten for gjeldende import.

Neste steg er en komplett e-postforhåndsvisning med alle tilbud, dokumenterte rabatter og tydelig merking av manglende historikk og uavklarte kilder. Extra ØST sin butikkdekning for Manglerud er fortsatt ubekreftet. Gjenbruk den nye klargjøringen som bevarer ulike rader når forhåndsvisningen bygges. Overgang til produksjon krever egen godkjenning og avtalt håndtering av eksisterende arbeidsflyter.
