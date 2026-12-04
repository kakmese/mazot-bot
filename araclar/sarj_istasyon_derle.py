# -*- coding: utf-8 -*-
"""Türkiye Elektrikli Araç (EV) Şarj İstasyonlarını derler -> sarjIstasyonlari.json

Kaynaklar
---------
1. OpenStreetMap (Overpass API): Türkiye'deki bütün `amenity=charging_station`
   kayıtları (node, way, relation; bisiklet/tekerlekli sandalye/USB hariç).
2. İlçe sınırları (geoBoundaries TUR ADM2, CC BY 4.0) + `src/data/ilceKoordinat.json`:
   her istasyonun il ve ilçe anahtarı poligon içi kontrolü (kıyı/yedekte en yakın
   ilçe merkezi) ile belirlenir.

Çıktı biçimi (v1)
-----------------
{
  "v": 1,
  "ornekVeri": false,
  "tarih": "YYYY-MM-DD",
  "o": ["trugo", "zes", ...],
  "il": ["istanbul-avrupa", ...],
  "ilce": ["besiktas", ...],
  "i": [[lat, lon, opIdx, ilIdx, ilceIdx, ad, acSayi, dcSayi, maxKw, soketMask], ...]
}
- opIdx / ilIdx / ilceIdx: -1 = bilinmiyor
- soketMask bitleri: 1 = CCS2, 2 = Type2, 4 = CHAdeMO (bilinmiyorsa varsayılan 3)
- maxKw: etiketlerden çıkarılır; yoksa DC ise 60, AC ise 22

Kullanım
--------
    python araclar/sarj_istasyon_derle.py <veri_klasoru> [--indir] [--cikti a.json b.json]
"""
import json
import math
import os
import re
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone

try:
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    sys.stderr.reconfigure(encoding='utf-8', errors='replace')
except Exception:
    pass

KOK = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ILCE_SINIR_URL = (
    'https://github.com/wmgeolab/geoBoundaries/raw/main/releaseData/'
    'gbOpen/TUR/ADM2/geoBoundaries-TUR-ADM2_simplified.geojson'
)
OVERPASS = [
    'https://overpass-api.de/api/interpreter',
    'https://overpass.private.coffee/api/interpreter',
    'https://overpass.osm.jp/api/interpreter',
    'https://overpass.kumi.systems/api/interpreter',
]
OVERPASS_SORGU = (
    '[out:json][timeout:300];'
    'area["ISO3166-1"="TR"][admin_level=2]->.tr;'
    '(nwr["amenity"="charging_station"](area.tr););'
    'out center tags;'
)
KOPYA_M = 45         # aynı operatörün 45 m içindeki kopya kayıtları birleşir
KOPYA_GENEL_M = 60   # bilinen resmi operatörün 60 m içindeki "bilinmeyen" kopyalar birleşir
MIN_ISTASYON = 500   # boş/bozuk yanıt koruması

ZES_URL = 'https://zes.net/Station/MarkerSet'
TRUGO_URL = 'https://trugo.com.tr/individual/network'
ASTOR_URL = 'https://map-api.echargo.com/api/app/list'
SARJFIYAT_ST_URL = 'https://sarjfiyat.net/api/stations'
SARJHARITASI_URL = 'https://sarjharitasi.tr/harita/'


# ── Normalleştirme ──────────────────────────────────────────────────────────
def anahtar(metin):
    """İl/ilçe anahtarı: 'Çanakkale' -> 'canakkale', '19 Mayıs' -> '19-mayis'."""
    if not metin:
        return ''
    t = str(metin).replace('İ', 'i').replace('I', 'ı').lower()
    for a, b in (
        ('ç', 'c'), ('ğ', 'g'), ('ı', 'i'), ('ö', 'o'), ('ş', 's'), ('ü', 'u'),
        ('â', 'a'), ('î', 'i'), ('û', 'u'),
    ):
        t = t.replace(a, b)
    return re.sub(r'[^a-z0-9]+', '-', t).strip('-')


def kelimeler(metin):
    return ' ' + anahtar(metin).replace('-', ' ') + ' '


# ── EV Operatör eşleştirme (40 tarifeli operatör + Tesla / Opet / BP Pulse / Total / Aytemiz) ─
# Kısa anahtarlar ('po', 'wat', 'zes', 'bp', 'rhg') yalnızca tam kelime olarak eşleşir.
OPERATOR_ESLER = [
    ('trugo',         ['trugo', 'togg trugo', 'togg', 'turgo']),
    ('esarj',         ['esarj', 'e sarj']),
    ('zes',           ['zes', 'zorlu enerji', 'zorlu energy']),
    ('sharz',         ['sharz net', 'sharz', 'charz net']),
    ('voltrun',       ['voltrun']),
    ('astor',         ['astor sarj', 'astorsarj', 'astor enerji', 'astor']),
    ('wat',           ['wat mobilite', 'wat mobility', 'wat']),
    ('aksa',          ['aksa sarj', 'aksasarj', 'aksa enerji']),
    ('shell',         ['shell recharge', 'shell']),
    ('po',            ['po e power', 'po epower', 'petrol ofisi e power', 'petrol ofisi epower', 'petrol ofisi', 'e power']),
    ('otopriz',       ['otopriz', 'oto priz']),
    ('tuncmatik',     ['tuncmatik charge', 'tuncmatik']),
    ('beefull',       ['beefull', 'bee full', 'beeful']),
    ('evbee',         ['ev bee', 'evbee']),
    ('otojet',        ['oto jet', 'otojet']),
    ('volti',         ['volti']),
    ('elaris',        ['elaris']),
    ('enyakit',       ['enyakit', 'en yakit']),
    ('5sarj',         ['5sarj', '5 sarj', 'bes sarj']),
    ('onlife',        ['onlife charge', 'onlife']),
    ('miggo',         ['miggo']),
    ('lumicle',       ['lumicle']),
    ('gioev',         ['gio ev', 'gioev']),
    ('oncharge',      ['oncharge', 'on charge']),
    ('ovolt',         ['ovolt']),
    ('sarjon',        ['sarjon']),
    ('ecobox',        ['ecobox', 'eco box']),
    ('geldol',        ['geldol', 'gel dol']),
    ('oniz',          ['oniz']),
    ('mypower',       ['mypower sarj', 'mypower', 'my power']),
    ('rhg',           ['rhg enerturk', 'enerturk', 'rhg']),
    ('epsis',         ['epsis']),
    ('arsima',        ['arsima energy', 'arsima']),
    ('fortis',        ['fortis']),
    ('multiforce',    ['multiforce', 'multi force']),
    ('wattarya',      ['wattarya']),
    ('dcharge',       ['dcharge', 'd charge']),
    ('santa',         ['santa']),
    ('mywest',        ['mywest', 'my west']),
    ('wisecar',       ['wisecar', 'wise car']),
    ('cvcharging',    ['cv charging', 'cv charging vehicles', 'charging vehicles cv', 'cw enerji', 'cv']),
    # Tarife listesi dışı yaygın EV ağları
    ('tesla',         ['tesla supercharger', 'tesla destination', 'tesla inc', 'tesla']),
    ('opet',          ['opet']),
    ('bppulse',       ['bp pulse', 'bppulse', 'bp']),
    ('totalenergies', ['totalenergies', 'total energies', 'total']),
    ('aytemiz',       ['aytemiz']),
]

WIKIDATA_OP = {
    'Q17089620': 'tesla',   # Tesla Supercharger
    'Q478214':   'tesla',   # Tesla, Inc.
    'Q154580':   'shell',
    'Q152057':   'bppulse',
    'Q154950':   'totalenergies',
    'Q2178623':  'totalenergies',
    'Q1656234':  'opet',
    'Q1574600':  'po',
    'Q689695':   'aytemiz',
}

# Varsayılan olarak güçlü DC ağı olan operatörler
DC_AGIRLIKLI = {
    'trugo': 180,
    'tesla': 250,
    'astor': 120,
    'esarj': 120,
    'zes': 120,
    'shell': 120,
    'po': 120,
    'beefull': 120,
    'wat': 120,
    'aksa': 120,
    'gioev': 120,
    'otojet': 120,
    'oncharge': 120,
    'ovolt': 120,
    'onlife': 120,
    'bppulse': 120,
    'totalenergies': 120,
}


def operator_bul(metin):
    if not metin:
        return None
    k = kelimeler(metin)
    bitisik = k.replace(' ', '')
    for op_id, esler in OPERATOR_ESLER:
        for e in esler:
            if f' {e} ' in k:
                return op_id
            e_bit = e.replace(' ', '')
            if len(e_bit) >= 5 and e_bit in bitisik:
                return op_id
    return None


def osm_operator(tags):
    wd = tags.get('brand:wikidata') or tags.get('operator:wikidata') or tags.get('network:wikidata')
    if wd in WIKIDATA_OP:
        return WIKIDATA_OP[wd]
    for k in ('brand', 'brand:tr', 'operator', 'network', 'name', 'name:tr', 'brand:en', 'name:en', 'description'):
        m = operator_bul(tags.get(k))
        if m:
            return m
    return None


def arac_istasyonu_mu(tags):
    """Tekerlekli sandalye, bisiklet, scooter veya telefon şarj noktalarını eler."""
    if any(k.startswith(('disused', 'abandoned', 'was:', 'demolished', 'construction')) for k in tags):
        return False
    if tags.get('motorcar') == 'no' or tags.get('wheelchair') == 'only' or tags.get('bicycle') == 'only':
        return False
    if tags.get('scooter') == 'only' or tags.get('moped') == 'only':
        return False
    metin = kelimeler(' '.join(str(tags.get(k) or '') for k in ('name', 'description', 'operator')))
    for yasak in ('tekerlekli', 'sandalye', 'engelli', 'telefon', '5v', 'bisiklet', 'scooter', 'e bike', 'ebike'):
        if f' {yasak} ' in metin or (len(yasak) >= 6 and yasak in metin.replace(' ', '')):
            return False
    # Sadece USB / schuko varsa ve araç soketi yoksa ele
    arac_soketi = any(
        k.startswith(('socket:type2', 'socket:chademo', 'socket:ccs', 'socket:type1', 'socket:tesla'))
        for k in tags
    )
    if not arac_soketi and any(k in tags for k in ('socket:usb', 'socket:usb_a', 'socket:usb_c')):
        return False
    return True


def _sayi_cikart(deger):
    if deger is None:
        return 0
    s = str(deger).strip().lower()
    if s in ('yes', 'true'):
        return 1
    if s in ('no', 'false', '0'):
        return 0
    # "TYPE 2 2 Soket 22 kW" veya "120kW" gibi değerleri ele
    if 'kw' in s or 'kva' in s:
        return 0
    m = re.match(r'^(\d+)$', s)
    if m:
        n = int(m.group(1))
        return n if 1 <= n <= 24 else 0
    return 0


def _kw_cikart(metin):
    """'250 kW', '180;180', '22kW', '11000 W' -> kW tam sayısı."""
    if not metin:
        return 0
    s = str(metin).strip().lower()
    en_buyuk = 0
    # Açık kW / kVA birimli değerler
    for m in re.finditer(r'(\d+(?:[.,]\d+)?)\s*(?:kw|kva)\b', s):
        val = float(m.group(1).replace(',', '.'))
        if 3 <= val <= 500:
            en_buyuk = max(en_buyuk, round(val))
    # W birimli değerler (örn. 22000 W)
    for m in re.finditer(r'(\d+(?:[.,]\d+)?)\s*w\b', s):
        val = float(m.group(1).replace(',', '.')) / 1000.0
        if 3 <= val <= 500:
            en_buyuk = max(en_buyuk, round(val))
    if en_buyuk > 0:
        return en_buyuk
    # Birimsiz sayılar (örn. "180;180" veya "22")
    for m in re.finditer(r'(\d+(?:[.,]\d+)?)', s):
        val = float(m.group(1).replace(',', '.'))
        if 3 <= val <= 500:
            en_buyuk = max(en_buyuk, round(val))
    return en_buyuk


def soket_ve_guc_coz(tags, op_id, tarifeli_dc_set):
    """(acSayi, dcSayi, maxKw, soketMask) döndürür.
    soketMask bitleri: 1 = CCS2, 2 = Type2, 4 = CHAdeMO.
    """
    mask = 0
    ac_sayi = 0
    dc_sayi = 0
    max_kw = 0

    # 1) Soket etiketleri
    for k, v in tags.items():
        if not k.startswith('socket:'):
            continue
        parcalar = k.split(':')
        if len(parcalar) == 2:
            tip = parcalar[1]
            adet = _sayi_cikart(v)
            if tip in ('type2_combo', 'ccs', 'type1_combo', 'tesla_supercharger', 'tesla_supercharger_ccs'):
                mask |= 1
                dc_sayi += adet if adet > 0 else (1 if str(v).lower() == 'yes' else 0)
            elif tip in ('type2', 'type2_cable', 'type1', 'tesla_standard'):
                mask |= 2
                ac_sayi += adet if adet > 0 else (1 if str(v).lower() == 'yes' else 0)
            elif tip == 'chademo':
                mask |= 4
                dc_sayi += adet if adet > 0 else (1 if str(v).lower() == 'yes' else 0)
        elif len(parcalar) >= 3 and parcalar[2] in ('output', 'power', 'maxpower'):
            max_kw = max(max_kw, _kw_cikart(v))

    # 2) Genel güç etiketleri
    for k in ('charging_station:output', 'maxpower', 'output', 'power'):
        if k in tags:
            max_kw = max(max_kw, _kw_cikart(tags[k]))

    # 3) capacity etiketi (bazı kayıtlarda '120kW' veya '180' gibi güç yazılmış!)
    cap_ham = str(tags.get('capacity') or '').strip()
    cap_sayi = 0
    if cap_ham:
        if re.search(r'(kw|kva)', cap_ham, re.IGNORECASE):
            max_kw = max(max_kw, _kw_cikart(cap_ham))
            m_soket = re.search(r'(\d+)\s*soket', cap_ham, re.IGNORECASE)
            if m_soket:
                cap_sayi = int(m_soket.group(1))
        elif cap_ham.isdigit():
            n = int(cap_ham)
            if n >= 30:
                max_kw = max(max_kw, min(n, 400))
            elif 1 <= n <= 24:
                cap_sayi = n

    # 4) İsim/açıklamada geçen kW gücü (örn. "Trugo 180 kW", "Eşarj 22KVA")
    metin_kw = ' '.join(str(tags.get(k) or '') for k in ('name', 'description', 'note', 'operator'))
    for m in re.finditer(r'(\d{2,3})\s*(?:kw|kva)\b', metin_kw, re.IGNORECASE):
        v = int(m.group(1))
        if 7 <= v <= 400:
            max_kw = max(max_kw, v)

    # 5) Eksik soket / AC-DC sayısı / maxKw tamamlama
    metin_k = kelimeler(metin_kw)
    dc_ipucu = (
        max_kw >= 30
        or ' supercharger ' in metin_k
        or ' dc ' in metin_k
        or ' hizli ' in metin_k
        or ' fast ' in metin_k
    )

    if mask == 0:
        if op_id == 'tesla':
            mask = 1  # CCS2
            dc_sayi = max(dc_sayi, cap_sayi or 4)
            ac_sayi = 0
            max_kw = max_kw or 250
        elif op_id == 'trugo':
            mask = 1  # CCS2
            dc_sayi = max(dc_sayi, cap_sayi or 2)
            ac_sayi = 0
            max_kw = max_kw or 180
        elif dc_ipucu:
            mask = 3  # CCS2 + Type2
            dc_sayi = max(dc_sayi, cap_sayi or 2)
            ac_sayi = max(ac_sayi, 1) if ' supercharger ' not in metin_k else 0
            max_kw = max_kw or 60
        else:
            # Yönerge: bilinmiyorsa varsayılan 3 (CCS2 + Type2)
            mask = 3
            if op_id in DC_AGIRLIKLI or op_id in tarifeli_dc_set:
                dc_sayi = max(dc_sayi, max(1, cap_sayi // 2) if cap_sayi >= 2 else 1)
                ac_sayi = max(ac_sayi, max(1, cap_sayi - dc_sayi) if cap_sayi >= 2 else 1)
                max_kw = max_kw or 60
            elif cap_sayi > 0:
                ac_sayi = cap_sayi
                dc_sayi = 0
                max_kw = max_kw or 22
            else:
                ac_sayi = 1
                dc_sayi = 1
                max_kw = max_kw or 60
    else:
        # Mask biliniyor ama soket adedi 0 kalmışsa
        if (mask & (1 | 4)) and dc_sayi == 0:
            dc_sayi = cap_sayi if (cap_sayi > 0 and not (mask & 2)) else 1
        if (mask & 2) and ac_sayi == 0:
            ac_sayi = cap_sayi if (cap_sayi > 0 and not (mask & (1 | 4))) else 1

    # Son maxKw kuralı: yoksa DC ise 60, AC ise 22
    if max_kw <= 0:
        if dc_sayi > 0:
            max_kw = 250 if op_id == 'tesla' else (180 if op_id == 'trugo' else 60)
        else:
            max_kw = 22

    return ac_sayi, dc_sayi, min(max_kw, 400), mask


# ── İstasyon adı temizliği ─────────────────────────────────────────────────
def ad_temizle(ad):
    ad = re.sub(r'\s+', ' ', (ad or '')).strip(' -.,/')
    if not ad:
        return ''
    return ad[:64]


# ── Mesafe ve ızgara ────────────────────────────────────────────────────────
def mesafe_m(a_lat, a_lon, b_lat, b_lon):
    x = math.radians(b_lon - a_lon) * math.cos(math.radians((a_lat + b_lat) / 2))
    y = math.radians(b_lat - a_lat)
    return 6371000 * math.hypot(x, y)


class Izgara:
    HUCRE = 0.002  # ~200 m

    def __init__(self):
        self.h = defaultdict(list)

    def _k(self, lat, lon):
        return (int(lat / self.HUCRE), int(lon / self.HUCRE))

    def ekle(self, lat, lon, x):
        self.h[self._k(lat, lon)].append(x)

    def yakin(self, lat, lon):
        a, b = self._k(lat, lon)
        for i in (-1, 0, 1):
            for j in (-1, 0, 1):
                yield from self.h.get((a + i, b + j), ())


# ── İlçe bulma (poligon + ilceKoordinat.json yedek) ────────────────────────
def _icinde(lat, lon, halka):
    ic = False
    n = len(halka)
    j = n - 1
    for i in range(n):
        xi, yi = halka[i]
        xj, yj = halka[j]
        if (yi > lat) != (yj > lat) and lon < (xj - xi) * (lat - yi) / (yj - yi) + xi:
            ic = not ic
        j = i
    return ic


class IlceBulucu:
    def __init__(self, geojson_yolu, fiyat_anahtarlari, ilce_merkez):
        self.merkez = ilce_merkez
        self.anahtarlar = fiyat_anahtarlari
        self.parcalar = []
        self.eslesmeyen = []

        if geojson_yolu and os.path.exists(geojson_yolu):
            ad_il = defaultdict(list)
            for il, ilceler in fiyat_anahtarlari.items():
                for ilce in ilceler:
                    ad_il[ilce].append(il)
            for f in json.load(open(geojson_yolu, encoding='utf-8'))['features']:
                g = f['geometry']
                poligonlar = [g['coordinates']] if g['type'] == 'Polygon' else g['coordinates']
                dis = [p[0] for p in poligonlar]
                lons = [x for h in dis for x, _ in h]
                lats = [y for h in dis for _, y in h]
                kutu = (min(lats), min(lons), max(lats), max(lons))
                il_ilce = self._eslestir(anahtar(f['properties']['shapeName']), dis, kutu, ad_il)
                if not il_ilce:
                    self.eslesmeyen.append(f['properties']['shapeName'])
                    continue
                self.parcalar.append((*kutu, dis, *il_ilce))

    def _merkez_icinde(self, il, ilce, dis):
        c = self.merkez.get(il, {}).get(ilce)
        if not c:
            return False
        return any(_icinde(c[0], c[1], h) for h in dis)

    def _eslestir(self, ad, dis, kutu, ad_il):
        parca = [p for p in ad.split('-') if p not in ('merkez', 'merkezi', 'district', 'ilce', 'merkezilce')]
        if parca and len(parca) < len(ad.split('-')):
            il = '-'.join(parca)
            if 'merkez' in self.anahtarlar.get(il, ()):
                return il, 'merkez'
            ad = il
        adaylar = [(il, ad) for il in ad_il.get(ad, [])]
        adaylar += [
            (il, 'merkez') for il in self.anahtarlar
            if 'merkez' in self.anahtarlar[il] and (ad == il or ad == 'merkez')
        ]
        if len(adaylar) == 1:
            return adaylar[0]
        icindekiler = [a for a in adaylar if self._merkez_icinde(*a, dis)]
        if len(icindekiler) == 1:
            return icindekiler[0]
        if adaylar:
            orta = ((kutu[0] + kutu[2]) / 2, (kutu[1] + kutu[3]) / 2)
            return min(
                adaylar,
                key=lambda a: mesafe_m(*orta, *(self.merkez.get(a[0], {}).get(a[1]) or self._il_ortasi(a[0]))),
            )
        for il, ilceler in self.merkez.items():
            for ilce, c in ilceler.items():
                if (ilce in self.anahtarlar.get(il, ())
                        and kutu[0] <= c[0] <= kutu[2]
                        and kutu[1] <= c[1] <= kutu[3]
                        and any(_icinde(c[0], c[1], h) for h in dis)):
                    return il, ilce
        return None

    def _il_ortasi(self, il):
        noktalar = list(self.merkez.get(il, {}).values())
        if not noktalar:
            return (0, 0)
        return (sum(p[0] for p in noktalar) / len(noktalar), sum(p[1] for p in noktalar) / len(noktalar))

    def bul(self, lat, lon):
        for a, b, c, d, dis, il, ilce in self.parcalar:
            if a <= lat <= c and b <= lon <= d and any(_icinde(lat, lon, h) for h in dis):
                return il, ilce
        en, en_m = None, 45000
        for il, ilceler in self.merkez.items():
            for ilce, (y, x) in ilceler.items():
                if self.anahtarlar and ilce not in self.anahtarlar.get(il, ()):
                    continue
                m = mesafe_m(lat, lon, y, x)
                if m < en_m:
                    en, en_m = (il, ilce), m
        return en or (None, None)


# ── İndirme ────────────────────────────────────────────────────────────────
def osm_indir(hedef):
    import requests
    bekle = 15
    for _ in range(5):
        for url in OVERPASS:
            try:
                r = requests.post(
                    url,
                    data={'data': OVERPASS_SORGU},
                    timeout=300,
                    headers={'User-Agent': 'OtoYakit-sarj-istasyon-derleyici/1.0'},
                )
                r.raise_for_status()
                d = r.json()
                els = d.get('elements', [])
                if len(els) >= MIN_ISTASYON:
                    with open(hedef, 'w', encoding='utf-8') as f:
                        json.dump(d, f, ensure_ascii=False)
                    print(f'OSM EV: {len(els)} kayıt ({url})')
                    return
                print(f'OSM EV {url}: yetersiz kayıt ({len(els)})')
            except Exception as e:
                print(f'OSM EV {url}: {type(e).__name__}: {e}')
        time.sleep(bekle)
        bekle *= 2
    raise SystemExit('OSM EV verisi indirilemedi (bütün Overpass aynaları başarısız).')


def sinir_indir(hedef):
    import requests
    try:
        r = requests.get(ILCE_SINIR_URL, timeout=120)
        r.raise_for_status()
        with open(hedef, 'wb') as f:
            f.write(r.content)
        print(f'geoBoundaries ADM2: {len(r.content):,} B')
    except Exception as e:
        print(f'UYARI: geoBoundaries indirilemedi ({e}); ilceKoordinat.json kullanılacak.')


def zes_indir(hedef):
    import requests
    try:
        r = requests.get(
            ZES_URL,
            timeout=30,
            headers={'User-Agent': 'Mozilla/5.0', 'Accept': 'application/json'},
        )
        r.raise_for_status()
        d = r.json()
        if isinstance(d, list) and len(d) >= 100:
            with open(hedef, 'w', encoding='utf-8') as f:
                json.dump(d, f, ensure_ascii=False)
            print(f'ZES: {len(d)} istasyon')
    except Exception as e:
        print(f'UYARI: ZES indirilemedi ({type(e).__name__}: {e})')


def _nuxt_coz(arr, deger, derinlik=0):
    if derinlik > 4:
        return deger
    if isinstance(deger, int) and 0 <= deger < len(arr):
        return _nuxt_coz(arr, arr[deger], derinlik + 1)
    if isinstance(deger, list):
        return [_nuxt_coz(arr, x, derinlik + 1) for x in deger]
    if isinstance(deger, dict):
        return {k: _nuxt_coz(arr, v, derinlik + 1) for k, v in deger.items()}
    return deger


def trugo_indir(hedef):
    import requests
    try:
        r = requests.get(
            TRUGO_URL,
            timeout=30,
            headers={'User-Agent': 'Mozilla/5.0'},
        )
        r.raise_for_status()
        m = re.search(r'<script[^>]+id="__NUXT_DATA__"[^>]*>(.*?)</script>', r.text, re.S)
        if not m:
            print('UYARI: Trugo __NUXT_DATA__ bulunamadı.')
            return
        arr = json.loads(m.group(1))
        st_idx_list = None
        for item in arr:
            if isinstance(item, dict) and 'stations' in item and isinstance(item['stations'], int):
                cand = arr[item['stations']]
                if isinstance(cand, list) and len(cand) >= 50:
                    st_idx_list = cand
                    break
        if not st_idx_list:
            print('UYARI: Trugo stations listesi bulunamadı.')
            return
        liste = []
        for idx in st_idx_list:
            ham = arr[idx] if isinstance(idx, int) and 0 <= idx < len(arr) else None
            if not isinstance(ham, dict):
                continue
            coords = _nuxt_coz(arr, ham.get('coordinates'))
            if not (isinstance(coords, list) and len(coords) == 2):
                continue
            lon, lat = coords[0], coords[1]
            if not (isinstance(lat, (int, float)) and isinstance(lon, (int, float))):
                continue
            name = _nuxt_coz(arr, ham.get('name')) or ''
            types = _nuxt_coz(arr, ham.get('chargingTypes')) or []
            liste.append({
                'name': str(name),
                'lat': float(lat),
                'lon': float(lon),
                'types': [str(t) for t in types] if isinstance(types, list) else [],
            })
        if len(liste) >= 100:
            with open(hedef, 'w', encoding='utf-8') as f:
                json.dump(liste, f, ensure_ascii=False)
            print(f'Trugo: {len(liste)} istasyon')
    except Exception as e:
        print(f'UYARI: Trugo indirilemedi ({type(e).__name__}: {e})')


def astor_indir(hedef):
    import requests
    try:
        r = requests.post(
            ASTOR_URL,
            json={
                'pageNumber': 1, 'count': 10000, 'isActive': None,
                'displayName': None, 'connectorType': None, 'cityId': None, 'countyId': None,
            },
            timeout=30,
            headers={
                'User-Agent': 'Mozilla/5.0',
                'Content-Type': 'application/json',
                'X-Requested-With': 'XMLHttpRequest',
                'Origin': 'https://astorsarj.com.tr',
                'Referer': 'https://astorsarj.com.tr/harita/',
            },
        )
        r.raise_for_status()
        items = (r.json().get('result') or {}).get('items') or []
        if len(items) >= 50:
            with open(hedef, 'w', encoding='utf-8') as f:
                json.dump(items, f, ensure_ascii=False)
            print(f'Astor: {len(items)} istasyon')
    except Exception as e:
        print(f'UYARI: Astor indirilemedi ({type(e).__name__}: {e})')


def sarjfiyat_indir(hedef):
    import requests
    try:
        r = requests.get(
            SARJFIYAT_ST_URL,
            timeout=30,
            headers={'User-Agent': 'OtoYakit-sarj-istasyon-derleyici/1.1', 'Accept': 'application/json'},
        )
        r.raise_for_status()
        d = r.json()
        sts = d.get('stations') if isinstance(d, dict) else d
        if isinstance(sts, list) and len(sts) >= 200:
            with open(hedef, 'w', encoding='utf-8') as f:
                json.dump(sts, f, ensure_ascii=False)
            print(f'sarjfiyat (OCM+OSM+Sharz): {len(sts)} istasyon')
    except Exception as e:
        print(f'UYARI: sarjfiyat istasyonları indirilemedi ({type(e).__name__}: {e})')


def sarjharitasi_indir(hedef):
    """EPDK lisanslı 13.000+ Türkiye EV istasyonu (sarjharitasi.tr/harita)."""
    import requests
    try:
        r = requests.get(
            SARJHARITASI_URL,
            timeout=35,
            headers={'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36'},
        )
        r.raise_for_status()
        m_ist = re.search(r'window\.istasyonlar\s*=\s*(\{.*?\});', r.text, re.S)
        if not m_ist:
            print('UYARI: sarjharitasi.tr window.istasyonlar bulunamadı.')
            return
        ist = json.loads(m_ist.group(1))
        marka_ad = {}
        m_mar = re.search(r'window\.markalar\s*=\s*(\[.*?\]);', r.text, re.S)
        if m_mar:
            for m in json.loads(m_mar.group(1)):
                if isinstance(m, dict) and m.get('code'):
                    marka_ad[m['code']] = (m.get('brandName') or m['code']).strip()
        if isinstance(ist, dict) and len(ist) >= 1000:
            with open(hedef, 'w', encoding='utf-8') as f:
                json.dump({'istasyonlar': list(ist.values()), 'markalar': marka_ad}, f, ensure_ascii=False)
            print(f'sarjharitasi (EPDK 179 ağ): {len(ist)} istasyon')
    except Exception as e:
        print(f'UYARI: sarjharitasi indirilemedi ({type(e).__name__}: {e})')


def _yasakli_metin_mi(metin):
    k = kelimeler(metin)
    for yasak in ('tekerlekli', 'sandalye', 'engelli', 'telefon', '5v', '1a', 'usb', 'bisiklet', 'scooter', 'e bike', 'ebike', 'phone'):
        if f' {yasak} ' in k or (len(yasak) >= 6 and yasak in k.replace(' ', '')):
            return True
    return False


# ── Derleme ────────────────────────────────────────────────────────────────
def derle(klasor):
    # İl/ilçe anahtar sözlüğü (veriler.json varsa ondan, yoksa ilceKoordinat.json'dan)
    merkez_yolu = next(
        y for y in (
            os.path.join(KOK, 'src', 'data', 'ilceKoordinat.json'),
            os.path.join(KOK, 'araclar', 'ilceKoordinat.json'),
        ) if os.path.exists(y)
    )
    ilce_merkez = json.load(open(merkez_yolu, encoding='utf-8'))

    veriler_yolu = os.path.join(KOK, 'veriler.json')
    if os.path.exists(veriler_yolu):
        veriler = json.load(open(veriler_yolu, encoding='utf-8'))
        fiyat_anahtarlari = {il: set(ilceler) for il, ilceler in veriler.items()}
    else:
        fiyat_anahtarlari = {il: set(ilceler) for il, ilceler in ilce_merkez.items()}

    # Tarifeli operatörler (hangilerinde DC var)
    tarifeli_dc = set()
    for ty in (os.path.join(KOK, 'src', 'data', 'sarjTarifeleri.json'), os.path.join(KOK, 'sarj-fiyatlar.json')):
        if os.path.exists(ty):
            td = json.load(open(ty, encoding='utf-8'))
            for o in td.get('operatorler', []):
                if any(o.get(k) for k in ('dc_standart', 'dc_hizli', 'dc_ultra', 'dc')):
                    tarifeli_dc.add(o.get('id'))
            break

    sinir_yolu = os.path.join(klasor, 'ilce_sinir.geojson')
    bulucu = IlceBulucu(sinir_yolu if os.path.exists(sinir_yolu) else None, fiyat_anahtarlari, ilce_merkez)

    osm_yolu = os.path.join(klasor, 'osm_ev.json')
    ham_els = json.load(open(osm_yolu, encoding='utf-8')).get('elements', []) if os.path.exists(osm_yolu) else []

    istasyonlar = []
    izgara = Izgara()
    kaynak_sayilar = Counter()
    elenen_arac_disi = 0

    def ekle_kayit(lat, lon, op_id, ad, ac, dc, kw, mask, oncelik, kaynak_ad):
        if not (35.8 <= lat <= 42.2 and 25.6 <= lon <= 44.9):
            return
        if ac == 0 and dc == 0:
            ac = 1
            kw = kw or 22
        ist = {
            'lat': lat,
            'lon': lon,
            'op': op_id,
            'ad': ad_temizle(ad),
            'ac': max(0, int(ac)),
            'dc': max(0, int(dc)),
            'kw': max(0, int(kw)),
            'mask': mask or 3,
            'zenginlik': oncelik + (5 if op_id else 0) + (3 if ad else 0) + (2 if kw > 0 else 0),
        }
        istasyonlar.append(ist)
        izgara.ekle(lat, lon, ist)
        kaynak_sayilar[kaynak_ad] += 1

    # 1) Resmi Operatör Kaynakları (en yüksek güvenilirlik)
    zes_yolu = os.path.join(klasor, 'zes.json')
    if os.path.exists(zes_yolu):
        for s in json.load(open(zes_yolu, encoding='utf-8')):
            lat, lon = s.get('latitude'), s.get('longitude')
            if lat is None or lon is None:
                continue
            ac = int(s.get('acConnectorCount') or 0)
            dc = int(s.get('dcConnectorCount') or 0) + int(s.get('hpcConnectorCount') or 0)
            hpc = int(s.get('hpcConnectorCount') or 0)
            kw = 180 if hpc > 0 else (60 if dc > 0 else 22)
            mask = (1 if dc > 0 else 0) | (2 if ac > 0 else 0)
            ekle_kayit(float(lat), float(lon), 'zes', s.get('name') or '', ac, dc, kw, mask or 3, 100, 'zes')

    trugo_yolu = os.path.join(klasor, 'trugo.json')
    if os.path.exists(trugo_yolu):
        for s in json.load(open(trugo_yolu, encoding='utf-8')):
            lat, lon = s.get('lat'), s.get('lon')
            if lat is None or lon is None:
                continue
            types = ' '.join(s.get('types') or []).lower()
            is_dc = 'dc' in types or 'high' in types or not types
            is_ac = 'ac' in types
            ac = 2 if is_ac else 0
            dc = 2 if is_dc else 0
            kw = 180 if is_dc else 22
            mask = (1 if is_dc else 0) | (2 if is_ac else 0)
            ekle_kayit(float(lat), float(lon), 'trugo', s.get('name') or '', ac, dc, kw, mask or 1, 100, 'trugo')

    astor_yolu = os.path.join(klasor, 'astor.json')
    if os.path.exists(astor_yolu):
        for s in json.load(open(astor_yolu, encoding='utf-8')):
            lat, lon = s.get('latitude'), s.get('longitude')
            if lat is None or lon is None:
                continue
            ac, dc, kw = 0, 0, 0
            for c in (s.get('connectors') or []):
                p = c.get('power') or 0
                if isinstance(p, (int, float)) and 3 <= p <= 500:
                    kw = max(kw, round(p))
                if c.get('type') == 2:
                    dc += 1
                else:
                    ac += 1
            if ac == 0 and dc == 0:
                if s.get('connectorType') == 2:
                    dc = 1
                else:
                    ac = 1
            kw = kw or (120 if dc > 0 else 22)
            mask = (1 if dc > 0 else 0) | (2 if ac > 0 else 0)
            ekle_kayit(float(lat), float(lon), 'astor', s.get('locationName') or s.get('displayName') or '', ac, dc, kw, mask or 3, 100, 'astor')

    # 1b) EPDK lisanslı tüm Türkiye ağı (sarjharitasi.tr — 13.400+ istasyon, 179 ağ)
    sh_yolu = os.path.join(klasor, 'sarjharitasi.json')
    if os.path.exists(sh_yolu):
        sh_veri = json.load(open(sh_yolu, encoding='utf-8'))
        marka_harita = sh_veri.get('markalar') or {}
        for s in sh_veri.get('istasyonlar') or []:
            lat, lon = s.get('LAT'), s.get('LNG')
            if lat is None or lon is None:
                continue
            try:
                lat_f, lon_f = float(lat), float(lon)
            except (TypeError, ValueError):
                continue
            kod = (s.get('Marka') or '').strip()
            gorunen_ad = marka_harita.get(kod) or kod
            # Bilinen ana operatörümüzle eşleşirse standart slug kullan; değilse temiz marka adını koru
            op_id = operator_bul(kod) or operator_bul(gorunen_ad)
            if not op_id and gorunen_ad:
                op_id = gorunen_ad
            ac = int(s.get('ACadet') or 0)
            dc = int(s.get('DCadet') or 0)
            cha = int(s.get('ChademoAdet') or 0)
            ac_guc = int(round(s.get('ACguc') or 0))
            dc_guc = int(round(s.get('DCguc') or 0))
            cha_guc = int(round(s.get('ChademoGuc') or 0))
            kw = max(ac_guc, dc_guc, cha_guc)
            if kw < 3 or kw > 500:
                kw = 120 if (dc > 0 or cha > 0) else 22
            dc_toplam = dc + cha
            mask = (1 if dc > 0 else 0) | (2 if ac > 0 else 0) | (4 if cha > 0 else 0)
            ekle_kayit(lat_f, lon_f, op_id, '', ac, dc_toplam, kw, mask or 3, 70, 'epdk_sarjharitasi')

    # 2) OpenStreetMap (Overpass)
    for e in ham_els:
        tags = e.get('tags', {})
        if not arac_istasyonu_mu(tags):
            elenen_arac_disi += 1
            continue
        lat = e.get('lat', e.get('center', {}).get('lat'))
        lon = e.get('lon', e.get('center', {}).get('lon'))
        if lat is None or lon is None:
            continue
        op_id = osm_operator(tags)
        ac_sayi, dc_sayi, max_kw, mask = soket_ve_guc_coz(tags, op_id, tarifeli_dc)
        ad = tags.get('name') or tags.get('name:tr') or ''
        ekle_kayit(float(lat), float(lon), op_id, ad, ac_sayi, dc_sayi, max_kw, mask, 30 + len(tags), 'osm')

    # 3) sarjfiyat.net/api/stations (OpenChargeMap + Sharz.net + OSM birleşimi)
    sf_yolu = os.path.join(klasor, 'sarjfiyat_st.json')
    if os.path.exists(sf_yolu):
        for s in json.load(open(sf_yolu, encoding='utf-8')):
            lat, lon = s.get('lat'), s.get('lng')
            if lat is None or lon is None:
                continue
            ad_ham = (s.get('name') or '').strip()
            op_ham = (s.get('operator') or '').strip()
            if _yasakli_metin_mi(f'{ad_ham} {op_ham}'):
                elenen_arac_disi += 1
                continue
            op_id = operator_bul(op_ham) or operator_bul(ad_ham)
            if op_id is None and str(s.get('id') or '').startswith('sharz'):
                op_id = 'sharz'
            kw = int(round(s.get('powerKW') or 0))
            if kw < 3 or kw > 500:
                kw = 0
            conn = max(1, min(int(s.get('connectors') or 1), 24))
            is_fast = bool(s.get('isFast')) or kw >= 30
            if is_fast:
                dc_sayi = conn
                ac_sayi = 0
                kw = kw or (DC_AGIRLIKLI.get(op_id, 60) if op_id else 60)
                mask = 1 if op_id in ('trugo', 'tesla') else 3
            else:
                ac_sayi = conn
                dc_sayi = 0
                kw = kw or 22
                mask = 2 if kw <= 22 else 3
            if ad_ham.lower() in ('şarj istasyonu', 'sarj istasyonu', 'charging station', 'bilinmiyor'):
                ad_ham = ''
            ekle_kayit(float(lat), float(lon), op_id, ad_ham, ac_sayi, dc_sayi, kw, mask, 20, 'sarjfiyat')

    # Kopya temizleme:
    # (a) Aynı operatörün 45 m içindeki tekrarlarını birleştir (AC/DC ve güç bilgilerini toplayarak)
    # (b) Bilinen operatörün 60 m içindeki "bilinmeyen" (op=None) kopyaları sil
    # (c) İki bilinmeyen kaydın 35 m içindeki tekrarını birleştir
    silinecek = set()
    for ist in istasyonlar:
        if id(ist) in silinecek:
            continue
        for x in izgara.yakin(ist['lat'], ist['lon']):
            if x is ist or id(x) in silinecek:
                continue
            d = mesafe_m(ist['lat'], ist['lon'], x['lat'], x['lon'])
            ayni_op = ist['op'] is not None and x['op'] == ist['op']
            biri_bilinmeyen = (ist['op'] is None) != (x['op'] is None)
            ikisi_bilinmeyen = ist['op'] is None and x['op'] is None

            if (ayni_op and d < KOPYA_M) or (ikisi_bilinmeyen and d < 35):
                tut, at = (ist, x) if ist['zenginlik'] >= x['zenginlik'] else (x, ist)
                tut['ac'] = max(tut['ac'], at['ac'])
                tut['dc'] = max(tut['dc'], at['dc'])
                tut['kw'] = max(tut['kw'], at['kw'])
                tut['mask'] |= at['mask']
                if not tut['ad'] and at['ad']:
                    tut['ad'] = at['ad']
                silinecek.add(id(at))
                if at is ist:
                    break
            elif biri_bilinmeyen and d < KOPYA_GENEL_M:
                tut, at = (ist, x) if ist['op'] is not None else (x, ist)
                tut['ac'] = max(tut['ac'], at['ac'])
                tut['dc'] = max(tut['dc'], at['dc'])
                tut['kw'] = max(tut['kw'], at['kw'])
                tut['mask'] |= at['mask']
                if not tut['ad'] and at['ad']:
                    tut['ad'] = at['ad']
                silinecek.add(id(at))
                if at is ist:
                    break
    istasyonlar = [x for x in istasyonlar if id(x) not in silinecek]

    # Sıkıştırılmış v1 çıktı
    operatorler, iller, ilceler = [], [], []
    ono, ino, ilceno = {}, {}, {}

    def no(sozluk, liste, deger):
        if deger is None:
            return -1
        if deger not in sozluk:
            sozluk[deger] = len(liste)
            liste.append(deger)
        return sozluk[deger]

    satirlar = []
    ilcesiz = 0
    for ist in sorted(istasyonlar, key=lambda x: (x['lat'], x['lon'])):
        il, ilce = bulucu.bul(ist['lat'], ist['lon'])
        if il is None:
            ilcesiz += 1
        ad = ist['ad']
        # İstasyon adı operatör adıyla birebir aynıysa yer kazanmak için boş bırak
        if ist['op'] and anahtar(ad) == ist['op']:
            ad = ''
        satirlar.append([
            round(ist['lat'], 5),
            round(ist['lon'], 5),
            no(ono, operatorler, ist['op']),
            no(ino, iller, il),
            no(ilceno, ilceler, ilce),
            ad,
            ist['ac'],
            ist['dc'],
            ist['kw'],
            ist['mask'],
        ])

    op_dagilim = Counter(operatorler[s[2]] if s[2] >= 0 else '?' for s in satirlar)
    il_sayisi = len({s[3] for s in satirlar if s[3] >= 0})
    ilce_sayisi = len({(s[3], s[4]) for s in satirlar if s[3] >= 0 and s[4] >= 0})
    eslesen = sum(1 for s in satirlar if s[2] >= 0)

    rapor = {
        'kaynaklar': dict(kaynak_sayilar),
        'elenen_arac_disi': elenen_arac_disi,
        'kopya_birlestirilen': len(silinecek),
        'toplam_istasyon': len(satirlar),
        'operator_eslesen': eslesen,
        'operator_bilinmeyen': len(satirlar) - eslesen,
        'farkli_operator': len(operatorler),
        'kapsanan_il': il_sayisi,
        'kapsanan_ilce': ilce_sayisi,
        'ilcesi_bulunamayan': ilcesiz,
        'ac_destekli': sum(1 for s in satirlar if s[6] > 0),
        'dc_destekli': sum(1 for s in satirlar if s[7] > 0),
        'yuksek_guc_120kw_ustu': sum(1 for s in satirlar if s[7] > 0 and s[8] >= 120),
        'operator_dagilimi': op_dagilim.most_common(30),
    }
    cikti = {
        'v': 1,
        'ornekVeri': False,
        'tarih': datetime.now(timezone.utc).strftime('%Y-%m-%d'),
        'o': operatorler,
        'il': iller,
        'ilce': ilceler,
        'i': satirlar,
    }
    return cikti, rapor


def soket_mask_coz(mask):
    liste = []
    if mask & 1:
        liste.append('CCS2')
    if mask & 2:
        liste.append('Type2')
    if mask & 4:
        liste.append('CHAdeMO')
    return liste


def _tarife_sozlugu(tarife_veri):
    sozluk = {}
    if not isinstance(tarife_veri, dict):
        return sozluk
    for op in tarife_veri.get('operatorler') or []:
        if not isinstance(op, dict):
            continue
        oid = op.get('id')
        if not oid:
            continue
        dc = None
        for k in ('dc_hizli', 'dc_standart', 'dc_ultra', 'dc'):
            v = op.get(k)
            if isinstance(v, (int, float)) and v > 0:
                dc = round(float(v), 2)
                break
        ac = op.get('ac')
        ac = round(float(ac), 2) if isinstance(ac, (int, float)) and ac > 0 else None
        sozluk[oid] = {
            'ad': op.get('ad') or op.get('operator') or oid,
            'dcFiyat': dc,
            'acFiyat': ac,
        }
    return sozluk


def yeni_istasyonlari_hesapla(eski_veri, yeni_veri, onceki_yeni_veri=None, tarife_veri=None, bugun=None):
    """Önceki ve yeni sarj_istasyonlari.json farkından gerçekten yeni açılan
    şarj istasyonlarını (son 14 gün kayan liste) çıkarır.
    """
    simdi_utc = datetime.now(timezone.utc)
    bugun_str = bugun or simdi_utc.strftime('%Y-%m-%d')
    tarifeler = _tarife_sozlugu(tarife_veri)

    mevcut_yeni = []
    if isinstance(onceki_yeni_veri, dict) and isinstance(onceki_yeni_veri.get('istasyonlar'), list):
        for kayit in onceki_yeni_veri['istasyonlar']:
            if not isinstance(kayit, dict) or not kayit.get('tarih'):
                continue
            try:
                t = datetime.strptime(kayit['tarih'][:10], '%Y-%m-%d').replace(tzinfo=timezone.utc)
                if (simdi_utc - t).days <= 14:
                    mevcut_yeni.append(kayit)
            except Exception:
                continue

    bugun_bulunan = []
    eski_satirlar = eski_veri.get('i') if isinstance(eski_veri, dict) else None
    yeni_satirlar = yeni_veri.get('i') if isinstance(yeni_veri, dict) else None

    if (
        isinstance(eski_satirlar, list)
        and isinstance(yeni_satirlar, list)
        and len(eski_satirlar) >= 5000
        and len(yeni_satirlar) >= int(len(eski_satirlar) * 0.85)
    ):
        eski_op = eski_veri.get('o') or []
        yeni_op = yeni_veri.get('o') or []
        yeni_il = yeni_veri.get('il') or []
        yeni_ilce = yeni_veri.get('ilce') or []

        hucre = 0.0025  # ~275 m
        eski_izgara = defaultdict(list)
        for s in eski_satirlar:
            lat, lon = s[0], s[1]
            op = eski_op[s[2]] if s[2] >= 0 and s[2] < len(eski_op) else None
            eski_izgara[(int(lat / hucre), int(lon / hucre))].append((lat, lon, op))

        for s in yeni_satirlar:
            lat, lon, oi, ili, ilcei, ad, ac_sayi, dc_sayi, kw, mask = s
            op = yeni_op[oi] if oi >= 0 and oi < len(yeni_op) else None
            il = yeni_il[ili] if ili >= 0 and ili < len(yeni_il) else None
            ilce = yeni_ilce[ilcei] if ilcei >= 0 and ilcei < len(yeni_ilce) else None
            if not il or (not op and not ad):
                continue

            gx, gy = int(lat / hucre), int(lon / hucre)
            var_mi = False
            for dx in (-1, 0, 1):
                if var_mi:
                    break
                for dy in (-1, 0, 1):
                    for elat, elon, eop in eski_izgara.get((gx + dx, gy + dy), ()):
                        d = mesafe_m(lat, lon, elat, elon)
                        if d < 120 or (op and eop == op and d < 220):
                            var_mi = True
                            break
                    if var_mi:
                        break
            if var_mi:
                continue

            t_bilgi = tarifeler.get(op) or {}
            op_ad = t_bilgi.get('ad') or (op.upper() if op and len(op) <= 4 else (op.title() if op else 'Şarj İstasyonu'))
            ist_id = f"{op or 'sarj'}_{int(round(lat * 10000))}_{int(round(lon * 10000))}"
            bugun_bulunan.append({
                'id': ist_id,
                'tarih': bugun_str,
                'lat': round(float(lat), 5),
                'lon': round(float(lon), 5),
                'operatorId': op,
                'operatorAd': op_ad,
                'sehir': il,
                'ilce': ilce,
                'ad': ad or '',
                'acSayi': int(ac_sayi or 0),
                'dcSayi': int(dc_sayi or 0),
                'maxKw': int(kw or 0),
                'soketler': soket_mask_coz(int(mask or 3)),
                'dcFiyat': t_bilgi.get('dcFiyat'),
                'acFiyat': t_bilgi.get('acFiyat'),
            })

        # Toplu kaynak kesintisi/yeniden aktarım sıçramasını bildirim yağmuruna çevirme
        if len(bugun_bulunan) > 250:
            print(f'UYARI: Tek seferde {len(bugun_bulunan)} yeni istasyon farkı (olası kaynak yenilenmesi); bildirim listesi atlandı.')
            bugun_bulunan = []

    # Birleştir + 150 m içi kopyaları ele + en yeniden eskiye sırala
    birlesik = []
    gorulen_id = set()
    for kayit in bugun_bulunan + mevcut_yeni:
        kid = kayit.get('id')
        if not kid or kid in gorulen_id:
            continue
        # Mevcut kaydın fiyatını da en güncel tarifeyle tazele
        t_bilgi = tarifeler.get(kayit.get('operatorId'))
        if t_bilgi:
            kayit = {
                **kayit,
                'operatorAd': t_bilgi.get('ad') or kayit.get('operatorAd'),
                'dcFiyat': t_bilgi.get('dcFiyat') if t_bilgi.get('dcFiyat') is not None else kayit.get('dcFiyat'),
                'acFiyat': t_bilgi.get('acFiyat') if t_bilgi.get('acFiyat') is not None else kayit.get('acFiyat'),
            }
        yakin_var = any(
            mesafe_m(kayit['lat'], kayit['lon'], x['lat'], x['lon']) < 150
            and kayit.get('operatorId') == x.get('operatorId')
            for x in birlesik
        )
        if yakin_var:
            continue
        gorulen_id.add(kid)
        birlesik.append(kayit)

    birlesik.sort(key=lambda x: (x.get('tarih') or '', x.get('maxKw') or 0), reverse=True)
    return {
        'v': 1,
        'guncelleme': simdi_utc.strftime('%Y-%m-%dT%H:%M:%SZ'),
        'bugunYeniSayi': len(bugun_bulunan),
        'istasyonlar': birlesik[:200],
    }


def _json_oku(yol):
    try:
        with open(yol, 'r', encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return None


def atomik_yaz(yol, veri):
    os.makedirs(os.path.dirname(os.path.abspath(yol)), exist_ok=True)
    gecici = f'{yol}.tmp'
    with open(gecici, 'w', encoding='utf-8') as f:
        json.dump(veri, f, ensure_ascii=False, separators=(',', ':'))
    os.replace(gecici, yol)


def _arg_listesi(args, bayrak):
    if bayrak not in args:
        return []
    idx = args.index(bayrak) + 1
    out = []
    while idx < len(args) and not args[idx].startswith('--'):
        out.append(args[idx])
        idx += 1
    return out


def main():
    args = sys.argv[1:]
    if not args:
        print(__doc__)
        sys.exit(2)
    klasor = args[0]
    os.makedirs(klasor, exist_ok=True)
    ciktilar = _arg_listesi(args, '--cikti') or [os.path.join(KOK, 'src', 'data', 'sarjIstasyonlari.json')]
    yeni_ciktilar = _arg_listesi(args, '--yeni')
    tarife_arg = _arg_listesi(args, '--tarife')
    tarife_yolu = tarife_arg[0] if tarife_arg else os.path.join(KOK, 'sarj-fiyatlar.json')

    # Yazmadan önce mevcut dosyaları oku (yeni açılan istasyon farkı için)
    eski_veri = None
    for yol in ciktilar:
        eski_veri = _json_oku(yol)
        if eski_veri:
            break
    onceki_yeni_veri = None
    for yol in yeni_ciktilar:
        onceki_yeni_veri = _json_oku(yol)
        if onceki_yeni_veri:
            break
    tarife_veri = _json_oku(tarife_yolu) or _json_oku(os.path.join(KOK, 'src', 'data', 'sarjTarifeleri.json'))

    if '--indir' in args:
        sinir_indir(os.path.join(klasor, 'ilce_sinir.geojson'))
        zes_indir(os.path.join(klasor, 'zes.json'))
        trugo_indir(os.path.join(klasor, 'trugo.json'))
        astor_indir(os.path.join(klasor, 'astor.json'))
        sarjharitasi_indir(os.path.join(klasor, 'sarjharitasi.json'))
        sarjfiyat_indir(os.path.join(klasor, 'sarjfiyat_st.json'))
        try:
            osm_indir(os.path.join(klasor, 'osm_ev.json'))
        except SystemExit as e:
            print(f'UYARI: {e}; diğer kaynaklarla devam ediliyor.')

    cikti, rapor = derle(klasor)
    if rapor['toplam_istasyon'] < MIN_ISTASYON:
        print(json.dumps(rapor, ensure_ascii=False, indent=2))
        raise SystemExit(
            f'Sonuç şüpheli derecede küçük ({rapor["toplam_istasyon"]} < {MIN_ISTASYON}); '
            'sarjIstasyonlari.json güncellenmedi.'
        )

    for yol in ciktilar:
        atomik_yaz(yol, cikti)
        print(f'Yazıldı: {yol} ({os.path.getsize(yol):,} B)')

    if yeni_ciktilar:
        yeni_cikti = yeni_istasyonlari_hesapla(eski_veri, cikti, onceki_yeni_veri, tarife_veri)
        rapor['bugun_yeni_istasyon'] = yeni_cikti['bugunYeniSayi']
        rapor['son_14_gun_yeni'] = len(yeni_cikti['istasyonlar'])
        for yol in yeni_ciktilar:
            atomik_yaz(yol, yeni_cikti)
            print(f'Yazıldı: {yol} ({os.path.getsize(yol):,} B · {yeni_cikti["bugunYeniSayi"]} yeni)')

    print(json.dumps(rapor, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
