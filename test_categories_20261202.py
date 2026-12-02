import json, re, sys
from collections import Counter
from pathlib import Path
from decimal import Decimal
from test_merge_20261202 import run, price

RULES = [
('Dyremat',r'dreamies|pedigree|dentastix|sheba|tasty minis|kattemat|hundemat|catnip|creamy chicken|^fish$|^poultry$'),
('Barn og baby',r'bleier|libero|babymat|barnemat'),
('Personlig pleie',r'bind,|tampong|truseinnlegg|always|inkontinens|håndsåpe|shampoo|balsam|sjampo'),
('Husholdning og rengjøring',r'zalo|jif|klorin|avløpsåpner|finish|sun maxpower|wc gel|wipe eddik|klesrulle|brillerens|skjermrens|serviett|kubbelys|kronelys|stekepanner'),
('Pålegg',r'pålegg|postei|sylte|ribberull|kokt skinke|gourmetskinke|jeg erfilet|jegerfilet|bøkerøkt skinke|strynskinke|serrano|nugatti|sjokade|syltetøy|rødbetsalat|peppermakrell|julesild|sursild'),
('Meieriprodukter og egg',r'fløte|meierismør|melange|margarin|yoghurt|kulturmjølk|gräddost|brunost|edamer|mozzarella|revet lettost|oster\b|\begg\b|melk\b'),
('Fisk og sjømat',r'laks|lutefisk|fiskekak|torsk|reker|makrell|sjømat|fiskefilet'),
('Middag og tørrvarer',r'toro|saus|gryter|tortilla|tortelloni|pasta|nudler|grøtris|risgrøt|wok|enchiladas|taco spice|hakkede tomater|ertestuing|surkål|rødkål nora|kålrotstappe|svisker|rødbeter i skiver|rødbeter skivede|pariseragurk|agurker i skiver|melis|vanilje|bakepulver|kanel|kokesjokolade|dronning sjokolade|selskaps sjokolade|konditorfarg|icing|glasur|baking glue|sugar decorations|pepperkakedeig|ferdigretter'),
('Kjøtt og fjørfe',r'kylling|kalkun|ribbe|pinnekjøtt|medister|pølse|vossakorv|bacon|skinke|kjøtt|entrecôte|biff'),
('Frukt og grønt',r'klementin|ananas|appelsin|mandelpotet|brokkolini|kålrot|crispisalat|paprika|avocado|avokado|rosenkål|hodekål|rødkål|kiwi|småtomat|mango|frukt|grønt'),
('Brød og bakervarer',r'brød|familiebriks|kardemommeskilling|rundstykke'),
('Frysevarer',r'grandiosa|pizza|diplom-is|royal crème|cookies & cream|iskrem'),
('Drikkevarer',r'pepsi|coca.cola|juice|limonade|sunniva|friele|kaffe|gløgg|sprudle|brus|alkoholfritt øl|änglamark drikk'),
('Snacks og godteri',r'sjokolade|geléhjerter|gelétopper|lakris|chips|potetgull|smash|bamsemums|småbiter|melkeknapper|kinder|nøtter|nøttemiks|chokobær|marsipan|julemarsipan|juleskum|skumnisser|julemiks|juleni[s]se|mandele[gg]+|julekuler|non stop|labans|mandler'),
]
ORDER=['Kjøtt og fjørfe','Fisk og sjømat','Frukt og grønt','Meieriprodukter og egg','Brød og bakervarer','Middag og tørrvarer','Frysevarer','Pålegg','Drikkevarer','Snacks og godteri','Husholdning og rengjøring','Personlig pleie','Barn og baby','Dyremat','Øvrige varer']
SECTIONS=['FAKTISKE TILBUD','KAMPANJER','PRISHISTORIKK']
def category(name):
    return next((c for c,p in RULES if re.search(p,name,re.I)), 'Øvrige varer')
def classify(v, p, b, source):
    d=str(v.get('discount') or '').strip(); n=v['name']; basis=v.get('price_basis'); conditions=str(v.get('conditions') or '')
    campaign=v.get('type')=='campaign' or bool(re.search(r'\d+\s*for\s*\d+',n+' '+str(v.get('price'))+' '+d,re.I))
    pct=None
    if not v.get('uncertain') and campaign and not re.search(r'bonus|opptil|fra\s',n+' '+d,re.I):
        m=re.fullmatch(r'(?:[-−]\s*)?(\d{1,2}(?:[,.]\d+)?)\s*%\s*(?:rabatt)?',d,re.I)
        if m and Decimal(m[1].replace(',','.'))>0: pct=float(Decimal(m[1].replace(',','.')))
    if campaign: section=SECTIONS[1]
    elif not v.get('uncertain') and basis in ('package','stk','kg','l') and p is not None and b is not None and 0<p<b and source=='vision':
        section=SECTIONS[0];pct=float((Decimal(b-p)*100/Decimal(b)).quantize(Decimal('.01')))
    else: section=SECTIONS[2]
    return dict(section=section,category=category(n),discount_pct=pct,name=n,source=source,price_ore=p,before_price_ore=b,details=v)
def build(data):
    result=[]
    for c in run(data):
        for r in c['rows']:
            item=classify(r['vision'],r['price_ore'],r['before_price_ore'],'vision');item.update(store=c['store'],page=r['page'],matched_api=r['api']);result.append(item)
        for a in c['api_unmatched']:
            pr=a.get('pricing') or {};v={'name':a['heading'],'type':'product','conditions':a.get('description'),'price_basis':'unknown','price':pr.get('price')}
            item=classify(v,price(pr.get('price')),price(pr.get('pre_price')),'api_unverified');item.update(store=c['store'],page=a.get('catalog_page'),matched_api=a);result.append(item)
    return sorted(result,key=lambda r:(SECTIONS.index(r['section']),ORDER.index(r['category']),r['discount_pct'] is None,-(r['discount_pct'] or 0),r['name'].casefold(),r['store']))
def main():
    assert category('Kyllingfilet')=='Kjøtt og fjørfe' and category('Kylling Dreamies')=='Dyremat' and category('Tine kremfløte')=='Meieriprodukter og egg'
    assert classify({'name':'Test','price_basis':'package'},5000,10000,'vision')['discount_pct']==50
    assert classify({'name':'Test','type':'campaign','discount':'-40%'},None,None,'vision')['discount_pct']==40
    assert classify({'name':'Test 3 for 2','type':'campaign'},None,None,'vision')['discount_pct'] is None
    assert classify({'name':'Test','price_basis':'package','uncertain':True},5000,10000,'vision')['discount_pct'] is None
    rows=build(json.loads(Path(sys.argv[1]).read_text()));print('TOTAL',len(rows));print(Counter(r['section'] for r in rows));print(Counter(r['category'] for r in rows))
    Path('category_report_20261202.json').write_text(json.dumps(rows,ensure_ascii=False,indent=2),encoding='utf-8')
    lines=['# Tilbudsjeger – testvisning','Prishistorikk: foreløpig ingen historisk sammenligning. API-only og usikre oppføringer må kontrolleres.']
    for s in SECTIONS:
        lines.append('\n## '+s)
        for c in ORDER:
            items=[r for r in rows if r['section']==s and r['category']==c]
            if not items:continue
            lines.append('\n### '+c)
            for r in items:
                d=r['details']; p=r['price_ore']; b=r['before_price_ore']; pct=r['discount_pct']; fmt=lambda v:f'{v/100:.2f}'.replace('.',',')+' kr' if v is not None else 'ukjent'
                lines.append(f"- {r['name']} – {r['store']} | {fmt(p)} | førpris: {fmt(b)} | {str(pct)+' % rabatt' if pct is not None else 'ingen bekreftet rabattprosent'} | {d.get('package') or ''} | {d.get('price_basis') or ''} | {d.get('discount') or ''} | {d.get('conditions') or ''} | {r['source']}" )
    Path('category_preview_20261202.md').write_text('\n'.join(lines),encoding='utf-8')
if __name__=='__main__':main()
