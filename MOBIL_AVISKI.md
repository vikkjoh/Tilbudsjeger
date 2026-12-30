# KIWI Ryen og MENY Manglerud

Den eksisterende oppdateringen starter mandag og torsdag kl. 04 norsk tid. Extra og REMA behandles først, deretter KIWI og MENY fra Tjek og til slutt kontrollerte MENY-tillegg. Jobben bildeanalyse i meny-avistillegg.yml supplerer deretter tilbudsfilen. Den krever en vellykket planlagt hovedkjøring samme dag og en etterfølgende MENY-jobb utløst via workflow_run. En manuell oppdatering av avisdata utløser ikke betalte kall. Det er ingen egen tidsplan.

For aktive kataloger representert i tilbudsfilen leses samtlige sider, også dem uten Tjek-priser. Først kontrolleres modelltilgang. Sidebufferen bruker bildeinnhold, modell, instruksjon og svarformat. Endrede sider og sider uten gyldig buffer analyseres med gpt-6.2-sol. Bufferen i GitHub Actions kan slettes av GitHub. Da må sidene analyseres på nytt. Høyst 70 analyseforsøk totalt per kjøring for de to nye kjedene. Ett forsøk per side. Kallgrensen er ikke et månedlig kronebeløp.

Eksisterende tilbud har forrang. Funn uten entydig grunnlag og mulige konflikter sendes til aviski-kontroll i GitHub Actions. Rapporten inneholder kun offentlig avisinformasjon. Se antall kall, gjenbruk og anslått USD-beløp i jobbsammendraget. Estimatet bruker 2 og 10 USD per million inn- og utgående tokens og omfatter bare rapportert forbruk for KIWI og MENY.

Test med Python 3.12, requests og Pillow. Kjør python -m unittest test_mobil_aviski test_meny_avistillegg test_meny_mobil_append_v1 test_kiwi_mobil_append_v2. Testene bruker ingen reelle modellkall. Ved feil forblir tidligere publiserte Tjek-data og manuelle tillegg tilgjengelige. Tilbakerulling kan gjøres ved å reversere endringen i meny-avistillegg.yml. Ingen endring av Cloudflare eller kvitteringer.
