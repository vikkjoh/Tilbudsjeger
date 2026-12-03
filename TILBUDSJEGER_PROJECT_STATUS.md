# Prosjektstatus 3. desember 2026

Les AGENTS.md først. Kontroller alltid kildekode og siste GitHub-kjøring mot denne statusen. Eksisterende filer og databaser skal bevares. Kommuniser på norsk.

## Arbeidsmåte for brukeren

Brukeren gjør omtrent 90 prosent av arbeidet på Android-mobil. Lenker fra ChatGPT åpnes ofte i en innebygd nettleser uten synlige faner. Oppsett skal derfor fungere med én side om gangen og færrest mulig kopieringer. Gi ett tydelig neste steg. Ikke forutsett at brukeren kan finne en delt Cloud Browser-fane eller veksle mellom flere faner.

Før opprettelse av en nøkkel må brukeren få vite at verdien bare vises én gang. Angi nøyaktig hvilket felt som skal kopieres før siden forlates. For mobiloppsettet kopieres én API-tokenverdi, og navnet R2_KEY tastes manuelt på GitHub slik at utklippstavlen beholder verdien. Hemmeligheter skal aldri sendes i chatten. Ikke be brukeren om å gjenta godkjenninger som allerede er gitt.

## Gjennomført og verifisert

- GitHub-prosjektet er vikkjoh/Tilbudsjeger. Brukeren har godkjent skrivetilgang. Overleveringen finnes som vedlegg i samtalen.
- Database V1, import V1 og backup V1 ble tidligere publisert og testet. En senere manuell opplasting endret rotfilen tilbudsjeger_database_v1.py til connect()-grensesnittet med et annet skjema. Import V1 og backup V1 er ikke kompatible med denne varianten. Behold gamle moduler og lag en ny importadapter før reelle tilbud skal importeres til siste skjema.
- Cloudflare CLI er installert og innloggingen er verifisert. Cloudflare-skills er installert. MCP-serveren er registrert, men separat MCP OAuth-innlogging er ufullført. CLI-kommandoer på denne arbeidsmaskinen trenger NODE_USE_ENV_PROXY=1.
- R2-bucket tilbudsjeger-database-v1 er opprettet med Standard-lagring og EU-jurisdiksjon. Offentlig r2.dev-tilgang er deaktivert. Ingen egendefinerte domener er tilknyttet.
- Backup V2 bruker konkret skjemafingeravtrykk og er uavhengig av applikasjonens skjema. R2 V2 verifiserer opplastet innhold og publiserer latest.json med atomisk ETag-betingelse. Skjemaendringer krever en egen overgang.
- 47 tester for gjeldende Database V1, backup V2 og R2 V2 bestod lokalt og i GitHub Actions i kjøring 47054968715 på commit 4715ff1042247903871db3a6e503b7ed6fc389ad.
- Test mot faktisk R2 fra arbeidsmaskinen bestod. En syntetisk database ble lastet opp og gjenopprettet. To samtidige skrivere ga nøyaktig én vinner og én konflikt. Bare et unikt r2-smoke-prefiks ble brukt. Tre snapshots ble beholdt.
- offers.sqlite3 er bevart. SHA-256 er 65ea20ff1c1bffcef5bfbcc4e32680c8dcec785c11158621b63b8616b9258c8c.

## Tilgangsbegrensninger og mobiloppsett

Brukeren godkjente egen GitHub CLI-innlogging som vikkjoh. Både den nye innloggingen og den opprinnelige integrasjonen får fortsatt HTTP 403 for Actions Secrets og Variables på denne arbeidsmaskinen. Nettverksmellomlaget kan sette inn integrasjonstilgang. Årsaken til at den nye OAuth-innloggingen ikke får effekt er ikke endelig bevist. Ingen støttet velger for en annen GitHub-identitet ble funnet. Ikke gjenta device-innlogging eller forsøk å omgå nettverkskontrollene.

Cloudflare CLI kan heller ikke liste brukerens eller kontoens API-tokens med gjeldende OAuth-tilgang. Ikke forutsett at ID-en til et token som brukeren lager kan hentes via CLI.

Tidligere veiledning ba brukeren legge inn to Secrets og to Variables. R2_MOBIL_OPPSETT_20261203.md beskriver en ny variant med bare én GitHub-hemmelighet, R2_KEY, som inneholder rå API-tokenverdi fra et R2 User API token. Et nytt program henter tokenets ID fra Cloudflares offisielle verifiseringsendepunkt og beregner S3 Secret Access Key som SHA-256 av tokenverdien. Agenten sender endepunkt og bucket som vanlige inndata ved manuell testkjøring. Dette endrer ingen eksisterende arbeidsflyter.

Varianten med én hemmelighet må fortsatt verifiseres mot brukerens token i GitHub Actions etter at R2_KEY er lagt inn. Lokale tester med simulerte API-svar er ikke en bekreftelse på dette eksterne steget. Denne kontrollen bruker simulerte svar fram til brukeren har lagt verdien i GitHub. Et forsøk på å opprette en ekstra midlertidig testnøkkel ble avvist av automatisk godkjenningskontroll. Den nye framgangsmåten trenger ingen ekstra testnøkkel. Dette beskriver løsningen for denne kontrollen, ikke et generelt forbud fra brukeren mot framtidig nøkkelopprettelse.

## Gjenstående

Fullfør mobiloppsettet med én verdi og test fra GitHub Actions. Tilpass deretter importen til gjeldende skjema med lagrede kandidatdata. Fortsett med komplett e-postforhåndsvisning, identitetskontroll og avklaring av butikkdekning. Extra ØST sin dekning av Manglerud er fortsatt ubekreftet.

Ingen ny produksjonsimport, e-postutsending eller tidsplan er aktivert av R2-arbeidet. Avtal produksjonsovergang og håndtering av gamle arbeidsflyter før aktivering.
