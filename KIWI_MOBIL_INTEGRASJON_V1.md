# KIWI i mobilutgaven

\`kiwi_mobil_append_v1.py\` henter aktive KIWI-kataloger fra Tjek/eTilbudsavis
med dealer-ID \`257bxm\` og legger tilbudene til \`mobilutgaver/offers.json\`.

Adapteren bruker bare strukturerte API-felt. Den bruker ikke betalte KI-kall.
Priser, førpriser, pakningsstørrelser, kildebilder og tilbudsperioder beholdes.
Uklare mengdeintervaller får \`basis: "unknown"\` og brukes ikke i
enhetsprissammenligninger.

KIWI-kilden publiserer i enkelte uker mer enn én aktiv katalog uten region- eller
butikk-ID. Adapteren beholder alle aktive katalogvarianter og fjerner bare
identiske tilbud. Prisvurderingen viser derfor «For lite datagrunnlag» når
variantene gir motstridende priser.

Workflowen \`.github/workflows/kiwi-mobil-append-v1.yml\` kjører mandag og torsdag
etter mobilutgaven, og kan også startes manuelt. Den erstatter først tidligere
KIWI-kort i feeden og legger deretter inn den nye aktive katalogen.
