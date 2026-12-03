# Komplett e-postforhåndsvisning fra lagrede data

Forhåndsvisningen bygger på candidate_fixture_20261202.json, import V2 og den gjeldende Database V1. Alle eksisterende filer er bevart. Det er ikke sendt e-post eller brukt betalte AI-kall.

## Innhold

| Del | Oppføringer |
| --- | ---: |
| FAKTISKE TILBUD | 103 |
| PRISHISTORIKK | 237 |
| KAMPANJER | 51 |
| Faste medlemsfordeler under kampanjedelen | 3 |
| Totalt | 394 |

Dette er 394 oppføringer fra kundeavisuttak og API, med uavklarte dubletter bevart. Det er ikke en bekreftelse på 394 forskjellige produkter. De 69 gruppene med mulige dubletter må vurderes før produksjon. Kildedata, vilkår og geografisk dekning er ikke fullt manuelt verifisert. Extra ØST sin dekning av Manglerud er fortsatt ubekreftet.

Dette datasettet har ingen sammenlignbare eldre, avsluttede tilbudsperioder. Forhåndsvisningen viser derfor ingen faktiske historiske rabattprosenter. Historikk som mangler, er uavklart eller mangler trygg identitet merkes. Tester med egne syntetiske perioder bekrefter at den nyeste, avsluttede perioden brukes, framtidige perioder utelates og prisøkninger beskrives som høyere pris.

## Prisgrunnlag og kampanjer

Førprisrabatter beregnes med Decimal fra oppgitte beløp i kundeavisuttaket, med eksplisitt HALF_UP-avrunding. Det betyr ikke at alle førprisene er kontrollert visuelt mot avisbildene. API-oppføringer får ikke en verifisert førprisrabatt eller et prisgrunnlag hentet fra en annen, lignende visjonsoppføring.

De sju flerkjøpsbesparelsene vises separat og sammenlignes med dokumentert stykkpris og antall. Pakningsbeskrivelser som «2 stk» multipliseres ikke en gang til. En kampanje med intervall for stykkprisen får ingen oppfunnet prosent. Faste bonusordninger merkes som medlemsfordeler. REMAs bonus med R beholder medlemsvilkåret selv om det eldre medlemsflagget manglet.

Oppgitt enhetspris beholdes som råtekst. For eksempel viser Tomtegløgg både 500 ml, pris 17,90, + pant og oppgitt enhetspris 11,93 pr. l. Forholdet merkes til kontroll. Forhåndsvisningen erstatter ikke kildeverdien med en egen literpris og gjetter ingen fortynning eller pantbeløp. Alle 54 kampanje- og medlemsoppføringer har ubekreftet periode i dette grunnlaget.

## Modell, formatering og filer

tilbudsjeger_email_preview_v1.py bygger et JSON-kompatibelt visningsgrunnlag med SELECT-kall. Modellen endrer ikke rådata eller database og matcher ingen nye produktidentiteter. Kjedene kombineres innenfor kategoriene fra AGENTS.md. Kjente rabatter eller historiske endringer sorteres synkende, og ukjente verdier kommer sist. Manuelle kategorier fra identifiserte databaseprodukter bevares.

tilbudsjeger_email_template_v1.py lager komplett HTML, Markdown og JSON i en ny mappe. Eksisterende mål avvises. HTML og Markdown beskytter mot aktiv kode fra kildetekst. Lenker må bruke HTTPS uten innloggingsopplysninger. HTML-en laster ingen eksterne bilder, skript eller skrifter. Kildelenkene beskrives som API-data, siden de dokumenterte adressene er Tjek REST-endepunkter.

```sh
python tilbudsjeger_email_template_v1.py candidate_fixture_20261202.json NY_MAPPE
```

Dette lager epost.html, epost.md og epost.json. Den nye manuelle arbeidsflyten **Lag og test komplett e-postforhåndsvisning**, i test-email-preview-v1.yml, kjører testpakken, lager filene og bevarer dem som en testartefakt i 14 dager. Ingen nøkler for e-post eller skytjenester brukes.

## Validering

Alle 139 tester bestod lokalt, inkludert 17 nye modelltester og åtte tester for formatering og filopprettelse. Testene dekker komplett innhold, tall, sortering, ekte tidligere testperioder, medlemsvilkår, ukjent prisgrunnlag, motstridende enhetspris, aktiv HTML-kode i kildetekst og beskyttelse av eksisterende filer.

HTML-en er kontrollert med lokal Chromium ved bredde 320, 390 og 740 piksler. Alle tre visningene inneholdt 394 oppføringer uten horisontal overflyt. Skjermbildene er gjennomgått. En mobiltilpasset PDF ble laget lokalt fra samme HTML, med søkbar tekst og 46 bokmerker. Den komplette listen gir 131 smale sider. Alle 394 tilbudskort med beløp og vilkår var med i PDF-tekstkontrollen. Gjennomgangskopien ligger i forhandsvisninger/epost_20261203.pdf og inneholder bare data fra den allerede publiserte kandidatfilen.

HTML-filen er 133 198 byte. Den er en komplett forhåndsvisning. Størrelse og faktisk visning i valgt e-postklient må avklares før produksjonsutsending. Ingen oppføringer er fjernet for å forkorte filen. PDF-en er laget som lesbar gjennomgangskopi på mobil. GitHub-arbeidsflyten lager HTML, Markdown og JSON, mens PDF-konverteringen er utført lokalt.

Neste steg er å gjennomgå oppsett og kjente kvalitetsavvik, avklare butikkdekning og dubletter, og deretter integrere den avklarte forhåndsvisningen med produksjonspipelinen. Produksjonsovergang, utsending og ny tidsplan krever fortsatt egen godkjenning.
