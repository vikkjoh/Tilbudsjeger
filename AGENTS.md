# Arbeidsinstruksjoner for Tilbudsjeger

- Kommuniser på norsk og gi ett tydelig neste steg om gangen. Kontroller filstier før du oppretter filer. Bruk nye, unike filnavn. Slett, overskriv eller gi nytt navn til eksisterende filer bare med ny, uttrykkelig tillatelse. Behold gamle versjoner og databaser som sikkerhetskopier.
- Les `TILBUDSJEGER_PROJECT_STATUS.md` når den finnes. Kontroller alltid faktisk kildekode, arbeidsflyter og logger mot overleveringen. Rapporter verifiserte testresultater, begrensninger og uavklarte spørsmål.
- Start med isolerte, lokale tester og lagrede testdata. Innhent godkjenning før e-postutsending, betalte AI-kall, produksjonsskriving eller aktivering av en tidsplan. Avtal overgang fra gamle arbeidsflyter for å unngå dobbeltutsending. Hold nøkler i GitHub Secrets, unngå persondata i det offentlige repoet og gjennomgå eventuell eksponering før produksjon.
- Overvåk Extra og REMA 1000 for Oslo (Manglerud). Extra ØST er en kandidat inntil butikkdekningen er bekreftet. Velg katalog basert på dokumentert geografi. Gjenta geografitester først når det finnes ny dokumentasjon.
- Bruk direkte bildeanalyse av kundeaviser sammen med Tjek API. Kontroller støtte for den tidligere testede modellen `gpt-6.2-sol` før betalte kjøringer. Nøkkelsett bildebufferen med bildeinnhold, modell, prompt og skjemaversjon. Lagre bare gyldige, vellykkede resultater i bufferen.
- Hold innhenting, AI, normalisering, produktidentitet, database og e-post modulære. Gjør validering, matching, kategorisering, beregning og sortering i Python. Bevar rådata og sporbarhet til kilden.
- Behold alle unike tilbud uten topp-N-filtrering. E-post skal på sikt gå mandag og torsdag kl. 06.00 i Europe/Oslo. Håndter sommertid.
- Bruk **FAKTISKE TILBUD** for dokumentert førpris over tilbudspris, **PRISHISTORIKK** for faktiske historiske sammenligninger (merk når historikk mangler) og **KAMPANJER** for eksplisitte prosentrabatter og flerkjøp. Merk faste medlemsfordeler separat. Beregn flerkjøpsbesparelse bare med dokumentert, entydig stykkpris og antall. Hold slike besparelser atskilt fra førprisrabatter.
- Bevar medlemsvilkår, pant, datoer, prisgrunnlag og øvrige betingelser. Bruk bare dokumenterte priser og rabatter, inkludert ved kampanjeillustrasjoner. Hold pakke-, stykk-, kilo- og literpriser atskilt. Bruk bare dokumentert avrent vekt og entydig størrelse.
- Kombiner kjedene innenfor hver kategori og sorter synkende på verifisert prosent eller faktisk historisk endring. Legg ukjente sist. Bruk denne kategorirekkefølgen.

1. Kjøtt og fjørfe
2. Fisk og sjømat
3. Frukt og grønt
4. Meieriprodukter og egg
5. Brød og bakervarer
6. Middag og tørrvarer
7. Frysevarer
8. Pålegg
9. Drikkevarer
10. Snacks og godteri
11. Husholdning og rengjøring
12. Personlig pleie
13. Barn og baby
14. Dyremat
15. Øvrige varer

- Skill merke, variant, størrelse, butikk eller region, prisgrunnlag og medlemsvilkår. Legg tvetydige treff i en vurderingskø med kildehenvisning. Bruk permanente produkt-ID-er uavhengig av navn og kategori, kildespesifikke aliaser, versjonerte migreringer, fremmednøkler og heltall i øre.
- Skill prisobservasjoner fra kampanjer. Historiske kundeavispriser beskriver kundeavistilbud. Sammenlign bare med tidligere, avsluttede tilbudsperioder. Behold `offers.sqlite3` urørt. Eldre historikk skal ikke migreres. Avtal varig lagring og sikkerhetskopiering før produksjonsbruk. GitHub Actions-cache er en midlertidig buffer.
