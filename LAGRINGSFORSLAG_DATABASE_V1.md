# Lagringsforslag for Database V1

Forslaget er utarbeidet 2. desember 2026. Anbefalingen er en privat Cloudflare R2-bucket med Standard-lagring og EU-jurisdiksjon. SQLite beholdes som databaseformat. GitHub Actions laster ned siste bekreftede versjon, gjør importen lokalt og publiserer en ny, fullstendig versjon.

Forslaget trenger brukerens valg av lagringssted og godkjenning av tilganger før skyressurser og produksjonsskriving tas i bruk. Leveransen omfatter en lokal backupmodul, isolerte tester og en manuell testarbeidsflyt. Leverandørintegrasjon, distribuerte konkurransetester og produksjonsaktivering gjenstår.

**Alternativene er vurdert ut fra dokumentasjonen til leverandørene.**

| Valg | Kostnad og egenskaper | Tilgang |
|---|---|---|
| Cloudflare R2 Standard, anbefalt | 10 GB-month, 1 million skrive-/listeoperasjoner og 10 millioner leseoperasjoner inkludert per måned. Videre lagring koster USD 0,015 per GB-month. Utgående datatrafikk er gratis. | Egen Cloudflare-konto, aktivert R2 og bucket-begrenset S3-nøkkel. |
| AWS S3 Standard | Regional pris for lagring, operasjoner og eventuell overføring. Oppstartskreditter avhenger av kontoen. | Egen AWS-konto, privat bucket og IAM-tilgang. GitHub OIDC kan gi kortvarige tilganger. |

R2-gratisgrensen gjelder samlet for kontoen og Standard-klassen. Videre operasjoner koster USD 4,50 per million Class A og USD 0,36 per million Class B. Fakturering avrundes etter leverandørens regler. Avgifter og valuta kommer i tillegg. [R2-priser](https://developers.cloudflare.com/r2/pricing/), [S3-priser](https://aws.amazon.com/s3/pricing/), [GitHub OIDC for AWS](https://docs.github.com/en/actions/how-tos/secure-your-work/security-harden-deployments/oidc-in-aws)

Den målte databasen fra kandidatfilen er 3 739 648 byte, omtrent 3,74 MB. Med denne størrelsen utgjør 100 fullstendige kopier omtrent 374 MB. Nye tilbudsperioder og rådata øker størrelsen, og hver fullkopi inneholder opparbeidet historikk. Ved 20 GB-month samlet R2-bruk gir lagringsdelen omtrent USD 0,15 utover gratisgrensen, forutsatt ubenyttet gratisnivå ellers. Dette er et regneeksempel. Forventningen ved dagens volum er USD 0 per måned innenfor gratisgrensene. [R2-priser](https://developers.cloudflare.com/r2/pricing/)

**Tilgang og plassering foreslås slik.**

- Velg EU-jurisdiksjon ved opprettelse av en egen bucket for Tilbudsjeger. Bruk jurisdiksjonens EU-endepunkt. GitHub-runnerens behandlingssted må vurderes særskilt ved et krav om EU-behandling gjennom hele kjeden. [R2-plassering](https://developers.cloudflare.com/r2/reference/data-location/)
- Hold offentlig bucket-tilgang og offentlige domener deaktivert. Gi GitHub et Object Read & Write-token begrenset til den valgte bucketen. Opprettelse av bucket og kontoadministrasjon håndteres i brukerens konto. [R2-tilgang](https://developers.cloudflare.com/r2/api/tokens/), [Offentlig bucket-tilgang](https://developers.cloudflare.com/r2/buckets/public-buckets/)
- Legg nøklene i GitHub Secrets som `TILBUDSJEGER_R2_ACCESS_KEY_ID` og `TILBUDSJEGER_R2_SECRET_ACCESS_KEY`. Bruk GitHub Variables for `TILBUDSJEGER_R2_ENDPOINT` og `TILBUDSJEGER_R2_BUCKET`. Konkrete verdier legges inn ved godkjent oppsett. [GitHub Secrets](https://docs.github.com/en/actions/security-for-github-actions/security-guides/using-secrets-in-github-actions)
- Behold databaser og rådata i den private lagringen. Det offentlige koderepoet inneholder programkode, testdata som allerede er publisert og testresultater uten personlige opplysninger.

**En fremtidig Actions-kjøring får denne publiseringssekvensen.**

1. Les `v1/latest.json` og ETag fra samme GET-svar. Manifestpekeren angir en unik revisjon, forrige revisjon, snapshot-nøkkel, SHA-256, størrelse og skjemaversjon. Uventet manglende tilstand stopper kjøringen. Førstegangsopprettelse får en uttrykkelig initialiseringsrutine.
2. Last ned det refererte snapshotet og backupmanifestet. Kontroller SHA-256, størrelse, V1-versjon, tabellantall, SQLite-integritet og fremmednøkler før lokal import.
3. Gjenopprett til en ny arbeidsfil. Den foregående, publiserte versjonen er tilgjengelig som sikkerhetskopi. Kjør importen transaksjonelt og opprett en ny konsistent fullkopi med SQLite Backup API.
4. Last opp database og manifest under nye nøkler i `v1/snapshots/<unik-revisjon>/`. Bruk `If-None-Match: *` for hvert nytt objekt. Last ned og verifiser den opplastede kopien før publisering.
5. Publiser ny `v1/latest.json` med `If-Match` mot den ETag-en som ble lest i steg 1. Første opprettelse bruker `If-None-Match: *`. En unik revisjons-ID i hver peker skiller også kjøringer med identisk databaseinnhold.
6. Ved `412 PreconditionFailed` avvises oppdateringen. Kjøringen leser nyeste tilstand og gjør importen på nytt fra den versjonen. Ved ukjent utfall etter en nettverksfeil leses pekeren for å avklare om egen revisjon ble publisert.

Betingelsene kontrolleres atomisk ved lagring i R2. Actions får i tillegg en felles concurrency-gruppe med `cancel-in-progress: false` ved produksjonsintegrasjon. Objektbetingelsene beskytter mot andre skrivere utenfor samme workflow. ETag brukes som leverandørens versjonsmarkør, og separat SHA-256 kontrollerer databaseinnholdet. Denne skysekvensen skal integrasjonstestes mot en privat testbucket etter godkjent lagringsvalg. [R2 betingede operasjoner](https://developers.cloudflare.com/r2/api/s3/conditional-operations/), [GitHub concurrency](https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/control-workflow-concurrency)

**Sikkerhetskopier og gjenoppretting får egne kontroller.**

Hver vellykket import gir en ny versjon. Forslaget er å beholde alle fullførte versjoner i oppstartsfasen, måle samlet lagring og avtale oppbevaring ved økende volum. Den nye løsningen registrerer størrelsen på hver kopi. En månedlig uavhengig eksport til brukerens private lagringssted bør inngå i oppsettet, med en separat gjenopprettingstest.

Ved gjenoppretting velges en kjent versjon. Den lastes ned og kontrolleres før en ny arbeidsdatabase åpnes. En senere tilbakeføring i skyen publiseres som en ny revisjon etter vanlig ETag-kontroll. Denne arbeidsmåten bevarer etterfølgende versjoner for gjennomgang.

Den lokale modulen `tilbudsjeger_database_backup_v1.py` bruker SQLite Backup API og leser kildefilen skrivebeskyttet. Backup-API-et lager et konsistent øyeblikksbilde også når kildebasen bruker WAL. Kopien lagres som en selvstendig database med DELETE-journalmodus. [SQLite Backup API](https://sqlite.org/backup.html), [Python 3.12 sqlite3.backup](https://docs.python.org/3.12/library/sqlite3.html#sqlite3.Connection.backup)

Modulen skriver database og manifest i en ny mappe. Den publiserer ferdige filer med hardlenker på samme lokale filsystem og publiserer manifestet sist. Verifisering kontrollerer størrelse, SHA-256, skjemaversjon, antall rader i alle ni V1-tabeller, integritet og fremmednøkler. Gjenoppretting bruker en ny filsti. Eksisterende hovedfiler og SQLite-sidefiler avvises. Avbrutte kopier kan etterlate en ny, ufullstendig mappe som verifiseringen avviser. Kalleren kan forsøke på nytt med et nytt mappenavn.

**Verifiseringen bruker lagrede kandidatdata og midlertidige databaser.**

Testpakken dekker full gjenoppretting av alle V1-rader og rådata, uendret kildefil, ny import etter gjenoppretting, bekreftede og ubekreftede WAL-transaksjoner, korrupte filer, feil manifest, fremmednøkkelbrudd, avbrutt publisering, tidsgrense, parallelle forsøk mot samme mål, eksisterende filer, symbolske lenker og beskyttelsen av `offers.sqlite3`.

Det lokale konkurransevernet testes med samtidige operasjoner mot samme filsti. Distribuert konkurransevern i R2 og tilgangsoppsettet avventer leverandørintegrasjonen. Resultater fra testkjøringen publiseres i den nye, manuelle arbeidsflyten `test-database-backup-v1.yml`.
