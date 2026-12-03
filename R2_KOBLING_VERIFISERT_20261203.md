# GitHub Actions og R2 er koblet og verifisert

Verifisert 3. desember 2026. Dette dokumentet oppdaterer oppsettsstatusen i TILBUDSJEGER_PROJECT_STATUS.md og R2_MOBIL_OPPSETT_20261203.md. De tidligere dokumentene og arbeidsflytene er bevart. Bruk nå **test-r2-mobile-token-v2.yml** ved ny tilkoblingstest.

## Bekreftet resultat

[GitHub Actions-kjøring 47070354187](https://github.com/vikkjoh/Tilbudsjeger/actions/runs/47070354187) fullførte med success på commit a714bb9eb29cdbb2e08412811a1657d7e761fd8d.

- Alle 77 tester bestod lokalt og i GitHub Actions.
- GitHub leverte R2_KEY fra repository Secrets til teststeget.
- Cloudflare bekreftet et aktivt **Account API token**. Den lagrede verdien var gyldig.
- En syntetisk database ble lastet opp, kontrollert og gjenopprettet med riktig innhold.
- To samtidige skrivere brukte samme grunnrevisjon. Én ble publisert og én ble avvist som konflikt. Gjenoppretting av den vinnende revisjonen inneholdt riktige data.
- Tre snapshots, tre manifester og én sistepeker ble beholdt under det isolerte testprefikset r2-smoke/47070354187/8e8459c9496842b3a2eb33f425a7d32e.

Lagringen er den tidligere opprettede private Standard-bucketen tilbudsjeger-database-v1 med EU-jurisdiksjon. Testen endret ingen bucketinnstillinger. Den opprettet ingen produksjonshistorikk under v2/.

## Hvorfor den første testen feilet

Den første kjøringen, 47069001727 på commit 4856f20, bestod de 60 frakoblede testene og stoppet ved tokenverifisering. Første programversjon støttet bare User API token. Brukerens lagrede token var et gyldig Account API token.

Den nye kjøringen bekreftet forskjellen uten å endre eller kopiere nøkkelen på nytt. User-verifiseringen svarte HTTP 401 med Cloudflare-kode 1000. Kontoens verifiseringsendepunkt svarte HTTP 200 og active. Deretter bestod S3-tilgangen og hele lagringstesten.

tilbudsjeger_r2_mobile_token_v2.py gjenbruker V1s nøkkelavledning og smoke-test. Den prøver Cloudflares faste brukeradresse og kontoens faste verifiseringsadresse ved en autentiseringsfeil. Nettverksadresser godtas ikke fra API-svaret. Omdirigering avvises, svartid og svarstørrelse er begrenset, og bare faste kategorier, HTTP-status og numeriske feilkoder skrives til loggen. Tokenverdier, token-ID-er og avledede hemmeligheter skrives ikke ut eller til filer.

## Gjeldende oppsett

Brukeren trenger én repository secret, **R2_KEY**, med den rå API-tokenverdien fra Cloudflare. V2 støtter både User og Account API tokens. Access Key ID og Secret Access Key er separate felt og er ikke verdien som skal limes inn i R2_KEY.

Programmet bruker verifiseringens token-ID som S3 Access Key ID og SHA-256 av den samme tokenverdien som Secret Access Key, i tråd med Cloudflares dokumentasjon. Agenten sender korrekt EU-endepunkt og bucket som vanlige inndata når arbeidsflyten startes. Det kreves ingen manuell innlegging av GitHub Variables i denne varianten.

Tilgangen til Secrets og Variables via API fra arbeidsmaskinen er fortsatt begrenset. Det hindrer ikke den fungerende testkjøringen, siden GitHub selv leverer R2_KEY til steget. Ikke gjenta GitHub CLI-innlogging som tiltak mot denne API-begrensningen.

## Veiledning videre

Brukeren gjør omtrent 90 prosent av arbeidet på mobil og har uttrykkelig bedt om mer spesifikke forklaringer. Oppgi nøyaktig menyvalg, knapp, feltnavn og verdi. Gi ett tydelig neste steg. Bruk skjermbildet som grunnlag når det finnes.

Før tokenopprettelse må brukeren få beskjed om at den hemmelige verdien bare vises én gang. For dette oppsettet heter feltet API token eller Token value. Verdien kopieres før siden forlates. I GitHub tastes det korte navnet R2_KEY manuelt, slik at utklippstavlen beholder tokenverdien. Den limes inn i Secret-feltet og lagres med Add secret. Hemmelige verdier skal gå direkte fra Cloudflare til GitHub.

Legg opp til én side om gangen. Lenker fra ChatGPT kan åpnes i en innebygd nettleser. En vanlig HTTPS-lenke kan ikke garanteres å starte Chrome. Ved behov for vanlig Chrome skal brukeren åpne Chrome-appen og skrive en kort adresse før en hemmelig verdi kopieres. Ikke be brukeren kopiere en ny nettadresse over tokenet på utklippstavlen. Ikke forutsett at brukeren finner faner i Cloud Browser.

## Neste utviklingsarbeid

R2-oppsettet er fullført for isolerte tester. Ingen ny e-postutsending, betalte AI-kall, produksjonsimport eller tidsplan er aktivert.

Neste utviklingssteg er en ny importadapter for skjemaet som den nåværende tilbudsjeger_database_v1.py oppretter med connect(). Den gamle importmodulen forventer den tidligere rekonstruerte varianten og må bevares som historikk. Bruk lagrede kandidatdata, backup V2 og frakoblede tester før reelle tilbud knyttes til R2.

Produksjonsovergang, oppbevaring, uavhengig eksport, komplett e-postforhåndsvisning og bekreftelse av Extra ØST sin butikkdekning gjenstår.
