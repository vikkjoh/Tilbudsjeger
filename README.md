# Tilbudsjeger

Starterprosjekt for daglig e-post med tilbud fra REMA 1000 og Extra.

## Viktig om datakilden
Prosjektet leser offentlig synlige tilbudssider hos eTilbudsavis/Tjek. Dette er
ikke en offisiell API-integrasjon fra REMA eller Coop. Kildeformat, tilgang og
vilkår kan endres. Hvis siden endres, vil scriptet stoppe med en tydelig feil
heller enn å sende en tom eller misvisende oversikt. Kontroller datakildens
vilkår før regelmessig automatisert bruk.

## Oppsett i GitHub Actions
1. Opprett et privat GitHub-repositorium og last opp filene.
2. Gå til Settings → Secrets and variables → Actions → New repository secret.
3. Opprett disse hemmelighetene:
   - `SMTP_HOST` – SMTP-serveren til e-postleverandøren
   - `SMTP_PORT` – vanligvis `587`
   - `SMTP_USER` – brukernavn for SMTP
   - `SMTP_PASSWORD` – SMTP-passord eller app-passord
   - `EMAIL_FROM` – avsenderadresse
   - `EMAIL_TO` – mottakeradresse
4. Gå til Actions og aktiver workflows.
5. Kjør workflowen manuelt første gang med «Run workflow».

Ikke legg passord eller hemmeligheter direkte i Python-filen eller Git.

## Tidspunkt
GitHub Actions bruker UTC. `0 6 * * *` tilsvarer 07:00 norsk vintertid
og 08:00 sommertid. Endre cron til `0 5 * * *` hvis du heller vil ha
07:00 sommertid (06:00 vintertid). GitHub planlagte kjøringer kan bli forsinket.

## Rangering
Første kjøring bruker rabattinformasjon som kilden oppgir. Etter hvert lagres
observerte priser i SQLite, og tilbud kan sammenlignes med tidligere pris på
samme produkt i samme butikk. Historikken blir mer nyttig etter minst tre
observasjoner. En rabattprosent eller score er et estimat, ikke en garanti
for at varen er billigst i markedet.

## Test lokalt
```bash
pip install -r requirements.txt
DRY_RUN=true python tilbudsjeger.py
```
