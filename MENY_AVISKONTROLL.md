# Tillegg fra MENY-avisen

Sjekk alle sidene i hver ny avis mot prisradene. Lag en ny fil i avisdata med katalog-ID som navn og samme struktur som N7llx6GE.json. Bruk kun dokumenterte priser og vilkår. Oppgi kilde og side. Et produktutvalg med felles tilbud registreres én gang. Kontroller også annonser som gjentas på flere sider. Hold fast bonus adskilt fra rabatt, og bruk null i priceOre når beløp mangler.

Avis N7llx6GE ble kontrollert 30. desember 2026. Alle 15 sider ble lest. 39 prisrader ga 38 unike tilbud. I tillegg finnes tre andre kronepriser, fire prosenttilbud, sju flerkjøp og to faste medlemsfordeler. Forsiden oppgir 25.–31. desember. Tilleggene begrenses til gjeldende mobilutgave.

Etter import og ved endring av avisdata på main kjører GitHub Actions kontrollen. Nye aviser uten tilleggsfil gir en advarsel i GitHub Actions. Bildeavlesningen er manuell. Verken ny tidsplan eller betalt KI brukes. Prisgrafen og historikken beregnes på nytt når filen endres.

Test med python3 -m unittest test_meny_avistillegg fra rotmappen.
