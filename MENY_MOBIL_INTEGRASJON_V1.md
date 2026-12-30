# MENY i mobilutgaven

Kilden er [MENY Manglerud, Oslo](https://etilbudsavis.no/MENY/butikker/fOAr_n6Mu5gzeff9oQ7mR).
[Tjek](https://squid-api.tjek.com/v2/catalogs?dealer_id=4333pm&store_id=fOAr_n6Mu5gzeff9oQ7mR)
filtreres på både kjede og butikk. Kundeavisen må være merket for alle butikker eller
for Manglerud. Hver pris får gyldighetsperioden som er felles for annonsen og avisen.
Andre butikkers utgavedatoer beholdes.

Tjek oppga 57 oppføringer i uke 53-avisen N7llx6GE, men tilbudsendepunktet
returnerte 39 prisrader ved kontroll 30. desember 2026. Like tilbud på flere
sider slås sammen. Oppføringer uten en dokumentert pris i NOK faller utenfor.
Kampanjer og vilkår som bare finnes i avisbildet, fanges ikke opp automatisk.
Ingen betalt bildeanalyse eller innlogging brukes.

Kjør `python3 -m unittest test_meny_mobil_append_v1 test_kiwi_mobil_append_v2`
uten nett. `python3 meny_mobil_append_v1.py` leser Tjek uten å lagre noe.
`--feed mobil-feed/offers.json` erstatter bare MENY-radene i den lokale filen.
Kjør deretter `python3 mobil_prishistorikk_v1.py` og `python3 mobil_prisgraf.py`
med hele Git-historikken for mobilutgaver tilgjengelig i mobil-feed.

Arbeidsflyten bruker samme kø som de øvrige oppdateringene og kjøres etter en
vellykket KIWI Oslo-jobb. Ved innføring utløser endring av selve arbeidsflytfilen
på main også bygging og publisering. Manuell start tester uten å publisere.
Begge JSON-filene publiseres samlet. Ved kildefeil eller manglende gyldige
priser avbrytes arbeidet før publisering. Ingen KIWI-filer eller tidsplaner endres.
