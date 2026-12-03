# R2-oppsett med én kopiering

Denne varianten er laget for mobil. Brukeren trenger én GitHub-hemmelighet, R2_KEY. Den gamle veiledningen med to Secrets og to Variables er bevart i R2_OPPSETT_20261203.md. Velg én oppsettsvariant ved testkjøring.

## Verdien som skal kopieres

Bruk et R2 **User API token**, avgrenset til Object Read & Write for tilbudsjeger-database-v1. På bekreftelsessiden kopieres verdien i feltet **API token**. Denne rå tokenverdien er forskjellig fra Access Key ID og Secret Access Key. Den nye varianten bruker API-tokenverdien.

**Tokenverdien vises bare ved opprettelsen. Kopier den før bekreftelsessiden forlates.** Hvis en ny tokenverdi trengs, forklar dette før brukeren oppretter tokenet. En lukket bekreftelsesside gir ingen mulighet til å hente fram den hemmelige verdien igjen.

Etter at API-tokenverdien er kopiert kan GitHub-siden åpnes. Opprett én repository secret under Settings > Secrets and variables > Actions. Tast navnet **R2_KEY** manuelt. Lim tokenverdien inn i Secret-feltet og velg Add secret. Ikke kopier navnet eller en ny nettadresse over tokenverdien i utklippstavlen. Hemmeligheten skal gå direkte fra Cloudflare til GitHub.

Man kan bruke én side om gangen. Samtidig åpne faner er ikke nødvendig. Hvis brukeren foretrekker vanlig Chrome, kan lenken kopieres til Chrome **før** tokenverdien kopieres, eller nettsidens meny kan brukes til å åpne i ekstern nettleser. Ikke anta at en innebygd ChatGPT-nettleser viser Chrome-faner.

## Det agenten gjør

Etter bekreftelse på at R2_KEY er lagret starter agenten den manuelle arbeidsflyten test-r2-mobile-token-v1.yml med riktig EU-endepunkt og bucket som vanlige inndata. Brukeren skal ikke måtte kopiere disse opplysningene.

Arbeidsflyten kjører lokale tester før steget som får hemmeligheten. Programmet verifiserer tokenet mot den faste adressen https://api.cloudflare.com/client/v4/user/tokens/verify, uten omdirigering. Svaret må angi success=true, status=active og en gyldig token-ID. Tilgangs-ID-en er tokenets ID, og S3-hemmeligheten beregnes som SHA-256 av API-tokenverdien, slik Cloudflare dokumenterer. Ingen av de hemmelige verdiene skrives til logger eller til filer.

Et vanlig Secret Access Key-felt eller et Account API token er ikke støttet av denne varianten. Feil skal stoppe testen med en nøytral melding uten token eller API-svar. Endepunktet må bruke HTTPS og R2s EU-jurisdiksjon.

Testen bruker eksisterende smoke V2-funksjon med et nytt r2-smoke/<kjørings-ID>/<unik-ID>-prefiks. Den laster opp og gjenoppretter syntetiske data, og prøver to samtidige skrivere. Produksjonshistorikk opprettes ikke. Eksisterende arbeidsflyter endres ikke.

## Hva som er verifisert

Alle 60 lokale tester bestod, inkludert 13 tester for det nye tokenoppsettet. Den underliggende R2 V2-integrasjonen har bestått lokal test mot faktisk R2. Variasjonen med én API-tokenverdi testes lokalt med simulerte verifiseringssvar. En faktisk godkjent verifisering med brukerens token og test fra GitHub Actions gjenstår til R2_KEY er lagret. Ikke rapporter dette som ferdig før den kjøringen er bekreftet.

Cloudflare dokumenterer token-ID og SHA-256-avledning i [R2-autentisering](https://developers.cloudflare.com/r2/api/tokens/) og verifiseringssvaret i [Verify Token](https://developers.cloudflare.com/api/resources/user/subresources/tokens/methods/verify/).
