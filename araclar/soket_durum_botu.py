# -*- coding: utf-8 -*-
"""OtoYakıt — Canlı EV Soket Doluluk / Boşluk Yoklayıcısı (0 ₺, Sıfır Bağımlılık)

Türkiye genelinde 20+ kamuya açık, anahtarsız operatör servisinden gerçek zamanlı
soket durumlarını (boş / dolu / arızalı / bakımda) toplar ve sıkıştırılmış
`soket_durum.json` üretir. Uydurma doluluk üretmez.

Canlı Soket Doluluk Ağları (0 ₺, anahtarsız):
  1. CV Charging       — canlı soket müsait / kullanımda / offline
  2. Ovolt             — canlı AC & DC boş/toplam soket sayıları
  3. En Yakıt          — canlı tekil soket Müsait / Charging / Pasif
  4. Astor Şarj        — canlı tekil soket boş / dolu / arızalı (echargo)
  5. Aksa Şarj         — canlı tekil soket boş / dolu / arızalı (echargo)
  6. Electroop OCPI2.2 — 13 Türk ağı: Otopriz, PO e-Power, Epsis, Lumicle, Geldol,
                         Neva Şarj, 360° Enerji, B-Charge, Pleco, Vale, Carbonage, Chargee, Moobi
Resmî Bakım / Servis Dışı Ağları:
  7. ZES               — canlı bakım (`isInMaintenance`)
  8. Trugo             — canlı servis dışı / kısıtlı (`status != 1`)

Kullanım:
  python araclar/soket_durum_botu.py             # tek sefer çalıştır
  python araclar/soket_durum_botu.py --sessiz    # görev zamanlayıcı için
  python araclar/soket_durum_botu.py --dongu 180 # 3 dk'da bir sürekli yokla
"""
import argparse
import concurrent.futures
import json
import math
import os
import re
import sys
import time
import urllib.request
from datetime import datetime, timezone

try:
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    sys.stderr.reconfigure(encoding='utf-8', errors='replace')
except Exception:
    pass

KOK = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36'

ECHARGO_URL = 'https://map-api.echargo.com/api/app/list'
ECHARGO_AGLAR = [
    ('astor', 'Astor Şarj', 'https://astorsarj.com.tr'),
    ('aksa',  'Aksa Şarj',  'https://aksasarj.com.tr'),
]
CVCHARGING_URL = 'https://cv-charging.com/views/api/get_istasyon_api.php'
OVOLT_URL = 'https://mobil-api.ovolt.com.tr/api/App/stations/cards'
ENYAKIT_URL = 'https://m.enyakit.com.tr/ea_Locations.aspx'
ZES_URL = 'https://zes.net/Station/MarkerSet'
TRUGO_URL = 'https://trugo.com.tr/individual/network'

# (electroop_subdomain, canonical_op_id, display_name)
ELECTROOP_AGLAR = [
    ('otopriz',   'otopriz',    'Otopriz'),
    ('e-power',   'po',         'PO e-Power'),
    ('epsis',     'epsis',      'Epsis'),
    ('lumicle',   'lumicle',    'Lumicle'),
    ('geldol',    'geldol',     'Geldol'),
    ('nevasarj',  'nevasarj',   'Neva Şarj'),
    ('360enerji', '360enerji',  '360° Enerji'),
    ('b-charge',  'bcharge',    'B-Charge'),
    ('pleco',     'pleco',      'Pleco'),
    ('vale',      'vale',       'Vale'),
    ('carbonage', 'carbonage',  'Carbonage'),
    ('chargee',   'chargee',    'Chargee'),
    ('moobiapp',  'moobiapp',   'Moobi'),
    ('k-sarj',    'ksarj',      'K-Şarj'),
    ('adze',      'adze',       'Adze'),
    ('power',     'powersarj',  'Powerşarj'),
    ('sarjstop',  'sarjstop',   'ŞarjStop'),
    ('powerpay',  'powerpay',   'PowerPay'),
    ('gsmcharge', 'gsmcharge',  'GSM Charge'),
    ('incharge',  'incharge',   'Incharge'),
    ('ecojet',    'ecojet',     'Ecojet'),
    ('g-charge',  'gcharge',    'G-Charge'),
    ('porty',     'porty',      'Porty'),
    ('greenwatt', 'greenwatt',  'Greenwatt'),
    ('sarjtak',   'sarjtak',    'ŞarjTak'),
]

ECHARGO_DURUM = {3: 'b', 2: 'u', 1: 'a'}


def op_norm(s):
    """JS soketYardimci.js ile birebir aynı ASCII operatör anahtarı."""
    t = str(s or 'ev').replace('İ', 'i').replace('I', 'ı').lower()
    for a, b in (('ç', 'c'), ('ğ', 'g'), ('ı', 'i'), ('ö', 'o'), ('ş', 's'), ('ü', 'u')):
        t = t.replace(a, b)
    t = re.sub(r'[^a-z0-9]+', '', t)
    return t or 'ev'


def _istek(url, method='GET', body=None, headers=None, timeout=20):
    h = {'User-Agent': UA, 'Accept': 'application/json, text/html, */*'}
    if headers:
        h.update(headers)
    data = None
    if body is not None:
        data = body if isinstance(body, bytes) else json.dumps(body).encode('utf-8')
        h.setdefault('Content-Type', 'application/json')
    req = urllib.request.Request(url, data=data, headers=h, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode('utf-8', errors='replace')


def _koordinat_anahtar(op_id, lat, lon):
    return f'{op_norm(op_id)}|{lat:.4f},{lon:.4f}'


def _mesafe_m(lat1, lon1, lat2, lon2):
    dlat = (lat2 - lat1) * 111320.0
    dlon = (lon2 - lon1) * 111320.0 * math.cos(math.radians((lat1 + lat2) * 0.5))
    return math.hypot(dlat, dlon)


def _paketle_gruplar(gruplar):
    durumlar = {}
    tb = tu = ta = 0
    for k, g in gruplar.items():
        t = g['b'] + g['u'] + g['a']
        if t <= 0:
            continue
        tb += g['b']
        tu += g['u']
        ta += g['a']
        genel = 'b' if g['b'] > 0 else ('u' if g['u'] > 0 else 'a')
        kayit = {'d': genel, 'b': g['b'], 'u': g['u'], 'a': g['a'], 't': t}
        if g.get('s'):
            kayit['s'] = g['s'][:12]
        durumlar[k] = kayit
    return durumlar, {
        'istasyon': len(durumlar),
        'canliSoket': True,
        'bos': tb,
        'dolu': tu,
        'arizali': ta,
    }


def _echargo_cek(op_id, origin):
    ham = json.loads(_istek(
        ECHARGO_URL,
        method='POST',
        body={
            'pageNumber': 1, 'count': 10000, 'isActive': None,
            'displayName': None, 'connectorType': None, 'cityId': None, 'countyId': None,
        },
        headers={
            'X-Requested-With': 'XMLHttpRequest',
            'Origin': origin,
            'Referer': origin + '/',
        },
        timeout=25,
    ))
    items = (ham.get('result') or {}).get('items') or []
    gruplar = {}
    for it in items:
        lat = it.get('latitude')
        lon = it.get('longitude')
        if not (isinstance(lat, (int, float)) and isinstance(lon, (int, float))):
            continue
        if not (35.5 <= lat <= 42.5 and 25.5 <= lon <= 45.0):
            continue
        k = _koordinat_anahtar(op_id, lat, lon)
        g = gruplar.setdefault(k, {'b': 0, 'u': 0, 'a': 0, 's': []})
        for c in it.get('connectors') or []:
            st_kod = c.get('connectorChargingState')
            st_ad = str(c.get('connectorChargingStateDisplayName') or '').lower()
            kod = ECHARGO_DURUM.get(st_kod)
            if not kod:
                if 'avail' in st_ad:
                    kod = 'b'
                elif 'busy' in st_ad or 'charg' in st_ad or 'occup' in st_ad:
                    kod = 'u'
                elif 'brok' in st_ad or 'fault' in st_ad or 'unavail' in st_ad:
                    kod = 'a'
                else:
                    continue
            g[kod] += 1
            tip_k = 2 if c.get('type') == 2 else 1
            guc = int(round(c.get('power') or 0))
            if len(g['s']) < 12:
                g['s'].append([tip_k, guc, kod])
    return _paketle_gruplar(gruplar)


def _cvcharging_cek():
    """CV Charging (CW Enerji) açık istasyon & canlı soket servisi."""
    ham = json.loads(_istek(CVCHARGING_URL, timeout=18))
    items = ham.get('istasyonlar') or []
    gruplar = {}
    for it in items:
        try:
            lat = float(it.get('latitude'))
            lon = float(it.get('longitude'))
        except (TypeError, ValueError):
            continue
        if not (35.5 <= lat <= 42.5 and 25.5 <= lon <= 45.0):
            continue
        b = int(it.get('musait') or 0)
        u = int(it.get('kullanimda') or 0) + int(it.get('mesgul') or 0)
        a = int(it.get('offline') or 0)
        if b + u + a <= 0:
            continue
        k = _koordinat_anahtar('cvcharging', lat, lon)
        g = gruplar.setdefault(k, {'b': 0, 'u': 0, 'a': 0, 's': []})
        g['b'] += b
        g['u'] += u
        g['a'] += a
    return _paketle_gruplar(gruplar)


def _ovolt_cek():
    """Ovolt açık mobil harita API'si (ac/dc 'boş/toplam' canlı sayıları)."""
    ham = json.loads(_istek(OVOLT_URL, method='POST', body=b'[]', timeout=20))
    items = (ham.get('result') or {}).get('stations') or []
    gruplar = {}

    def _bol(txt):
        m = re.match(r'^\s*(\d+)\s*/\s*(\d+)\s*$', str(txt or ''))
        return (int(m.group(1)), int(m.group(2))) if m else (0, 0)

    for it in items:
        lat = it.get('lat')
        lon = it.get('lon')
        if not (isinstance(lat, (int, float)) and isinstance(lon, (int, float))):
            continue
        if not (35.5 <= lat <= 42.5 and 25.5 <= lon <= 45.0):
            continue
        ac_b, ac_t = _bol((it.get('ac') or {}).get('text'))
        dc_b, dc_t = _bol((it.get('dc') or {}).get('text'))
        b = ac_b + dc_b
        t = ac_t + dc_t
        if t <= 0:
            continue
        u = max(0, t - b)
        k = _koordinat_anahtar('ovolt', lat, lon)
        g = gruplar.setdefault(k, {'b': 0, 'u': 0, 'a': 0, 's': []})
        g['b'] += b
        g['u'] += u
        powers = [int(round(p)) for p in (it.get('powers') or []) if isinstance(p, (int, float)) and p > 0]
        dc_kw = max([p for p in powers if p >= 30], default=60)
        ac_kw = max([p for p in powers if p < 30], default=22)
        for i in range(min(dc_t, 8)):
            g['s'].append([2, dc_kw, 'b' if i < dc_b else 'u'])
        for i in range(min(ac_t, 8)):
            g['s'].append([1, ac_kw, 'b' if i < ac_b else 'u'])
    return _paketle_gruplar(gruplar)


def _enyakit_cek():
    """En Yakıt açık harita sayfasından canlı soket durumları (Müsait / Charging / Pasif)."""
    html = _istek(ENYAKIT_URL, timeout=25)
    pat = re.compile(
        r"new google\.maps\.LatLng\(\s*([0-9.]+)\s*,\s*([0-9.]+)\s*\)\s*,\s*'[^']*'\s*,\s*'((?:\\'|[^'])*)'",
        re.S,
    )
    soket_pat = re.compile(
        r'Soket Tipi:.*?<b[^>]*>([^<]+)</b>.*?Durum\s*:\s*</b>\s*<b[^>]*>([^<]+)</b>',
        re.S | re.I,
    )
    kw_pat = re.compile(r'Gücü\(kWh\)\s*:\s*</b>\s*<b[^>]*>\s*([0-9]+)', re.I)

    gruplar = {}
    for m in pat.finditer(html):
        lat, lon = float(m.group(1)), float(m.group(2))
        if not (35.5 <= lat <= 42.5 and 25.5 <= lon <= 45.0):
            continue
        kart = m.group(3)
        kw_m = kw_pat.search(kart)
        ist_kw = int(kw_m.group(1)) if kw_m else 0
        soketler = soket_pat.findall(kart)
        if not soketler:
            continue
        k = _koordinat_anahtar('enyakit', lat, lon)
        g = gruplar.setdefault(k, {'b': 0, 'u': 0, 'a': 0, 's': []})
        for tip_s, dur_s in soketler:
            ds = dur_s.strip().lower()
            if any(w in ds for w in ('müsait', 'musait', 'avail', 'hazır', 'hazir')):
                kod = 'b'
            elif any(w in ds for w in ('charg', 'dolu', 'meşgul', 'mesgul', 'kullan')):
                kod = 'u'
            elif any(w in ds for w in ('pasif', 'arız', 'ariz', 'fault', 'offline', 'bakım', 'bakim')):
                kod = 'a'
            else:
                continue
            g[kod] += 1
            tip_k = 2 if any(w in tip_s.upper() for w in ('CCS', 'DC', 'CHADEMO')) else 1
            guc = ist_kw if tip_k == 2 else min(ist_kw or 22, 22)
            if len(g['s']) < 12:
                g['s'].append([tip_k, guc, kod])
    return _paketle_gruplar(gruplar)


def _electroop_cek(sub, op_id):
    """Electroop kamuya açık OCPI 2.2 /locations servisinden canlı EVSE durumları."""
    url = f'https://{sub}.mapcontentpartners.service.electroop.io/2.2/locations'
    ham = json.loads(_istek(url, timeout=18))
    if ham.get('status_code') != 1000 or not isinstance(ham.get('data'), list):
        return {}, {'istasyon': 0, 'canliSoket': True, 'bos': 0, 'dolu': 0, 'arizali': 0}

    gruplar = {}
    for loc in ham['data']:
        coords = loc.get('coordinates') or {}
        try:
            lat = float(coords.get('latitude'))
            lon = float(coords.get('longitude'))
        except (TypeError, ValueError):
            continue
        if not (35.5 <= lat <= 42.5 and 25.5 <= lon <= 45.0):
            continue
        k = _koordinat_anahtar(op_id, lat, lon)
        for ev in loc.get('evses') or []:
            st = str(ev.get('status') or '').upper()
            if st == 'AVAILABLE':
                kod = 'b'
            elif st in ('CHARGING', 'RESERVED', 'BLOCKED'):
                kod = 'u'
            elif st in ('OUTOFORDER', 'INOPERATIVE'):
                kod = 'a'
            else:
                # UNKNOWN -> uydurma durum üretme!
                continue
            g = gruplar.setdefault(k, {'b': 0, 'u': 0, 'a': 0, 's': []})
            g[kod] += 1
            conns = ev.get('connectors') or []
            c0 = conns[0] if conns else {}
            pt = str(c0.get('power_type') or '').upper()
            tip_k = 2 if pt == 'DC' or 'COMBO' in str(c0.get('standard') or '').upper() else 1
            kw = 0
            if c0.get('max_electric_power'):
                kw = int(round(float(c0['max_electric_power']) / 1000.0))
            elif c0.get('max_voltage') and c0.get('max_amperage'):
                kw = int(round(float(c0['max_voltage']) * float(c0['max_amperage']) / 1000.0))
            if len(g['s']) < 12:
                g['s'].append([tip_k, kw, kod])
    return _paketle_gruplar(gruplar)


def _zes_bakim_cek():
    arr = json.loads(_istek(ZES_URL, timeout=22))
    durumlar = {}
    bakimda = 0
    aktif = 0
    for st in arr:
        if not isinstance(st, dict):
            continue
        lat, lon = st.get('latitude'), st.get('longitude')
        if not (isinstance(lat, (int, float)) and isinstance(lon, (int, float))):
            continue
        k = _koordinat_anahtar('zes', lat, lon)
        if st.get('isInMaintenance'):
            durumlar[k] = {'d': 'm', 'n': 'ZES bakımda'}
            bakimda += 1
        else:
            durumlar[k] = {'d': 'o', 'n': 'ZES'}
            aktif += 1
    return durumlar, {'istasyon': len(arr), 'canliSoket': False, 'aktif': aktif, 'bakimda': bakimda}


def _nuxt_coz(arr, deger, derinlik=0):
    if derinlik > 4:
        return deger
    if isinstance(deger, int) and 0 <= deger < len(arr):
        return _nuxt_coz(arr, arr[deger], derinlik + 1)
    if isinstance(deger, list):
        return [_nuxt_coz(arr, x, derinlik + 1) for x in deger]
    return deger


def _trugo_durum_cek():
    html = _istek(TRUGO_URL, timeout=22)
    m = re.search(r'<script[^>]+id="__NUXT_DATA__"[^>]*>(.*?)</script>', html, re.S)
    if not m:
        return {}, {'istasyon': 0, 'canliSoket': False, 'aktif': 0, 'kisitli': 0}
    arr = json.loads(m.group(1))
    durumlar = {}
    toplam = kisitli = aktif = 0
    for item in arr:
        if not (isinstance(item, dict) and 'coordinates' in item and 'status' in item):
            continue
        coords = _nuxt_coz(arr, item.get('coordinates'))
        if not (isinstance(coords, list) and len(coords) == 2):
            continue
        lon, lat = coords[0], coords[1]
        if not (isinstance(lat, (int, float)) and isinstance(lon, (int, float))):
            continue
        toplam += 1
        ham_st = item.get('status')
        st = arr[ham_st] if isinstance(ham_st, int) and 0 <= ham_st < len(arr) else ham_st
        k = _koordinat_anahtar('trugo', lat, lon)
        if st != 1:
            durumlar[k] = {'d': 'm', 'n': 'Trugo servis dışı / kısıtlı'}
            kisitli += 1
        else:
            durumlar[k] = {'d': 'o', 'n': 'Trugo'}
            aktif += 1
    return durumlar, {'istasyon': toplam, 'canliSoket': False, 'aktif': aktif, 'kisitli': kisitli}


def _istasyon_indeksi_olustur(durumlar):
    """sarjIstasyonlari.json içindeki aynı operatör kayıtlarıyla 200 m içinde eşleştirme kurar."""
    yol = os.path.join(KOK, 'src', 'data', 'sarjIstasyonlari.json')
    if not os.path.exists(yol):
        return durumlar, 0

    veri = json.load(open(yol, encoding='utf-8'))
    ops = veri.get('o') or []
    izgara = {}
    for k, v in durumlar.items():
        op_id, ko = k.split('|', 1)
        la, lo = ko.split(',', 1)
        lat, lon = float(la), float(lo)
        izgara.setdefault((op_id, int(lat * 200), int(lon * 200)), []).append((lat, lon, v))

    # Yalnızca sarjIstasyonlari.json'da fiilen karşılığı olan anahtarları tutarak dosyayı yalın tut
    eslenen = {}
    dogrudan = 0
    yakin = 0
    for kayit in veri.get('i') or []:
        lat, lon, oi = kayit[0], kayit[1], kayit[2]
        if oi < 0 or oi >= len(ops):
            continue
        op_n = op_norm(ops[oi])
        ist_k = f'{op_n}|{lat:.4f},{lon:.4f}'
        if ist_k in durumlar:
            eslenen[ist_k] = durumlar[ist_k]
            dogrudan += 1
            continue
        by, bx = int(lat * 200), int(lon * 200)
        en_v = None
        en_m = 200.0
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                for dla, dlo, dv in izgara.get((op_n, by + dy, bx + dx), ()):
                    m = _mesafe_m(lat, lon, dla, dlo)
                    if m < en_m:
                        en_m = m
                        en_v = dv
        if en_v is not None:
            eslenen[ist_k] = en_v
            yakin += 1

    # Ayrıca ham canlı kayıtları da koru (yeni eklenen istasyonlar için)
    for k, v in durumlar.items():
        eslenen.setdefault(k, v)
    return eslenen, yakin


def calistir(sessiz=False):
    t0 = time.time()
    gorevler = [
        ('cvcharging', 'CV Charging', _cvcharging_cek),
        ('ovolt', 'Ovolt', _ovolt_cek),
        ('enyakit', 'En Yakıt', _enyakit_cek),
        ('zes', 'ZES', _zes_bakim_cek),
        ('trugo', 'Trugo', _trugo_durum_cek),
    ]
    for op_id, ad, orig in ECHARGO_AGLAR:
        gorevler.append((op_id, ad, lambda o=op_id, u=orig: _echargo_cek(o, u)))
    for sub, op_id, ad in ELECTROOP_AGLAR:
        gorevler.append((op_id, ad, lambda s=sub, o=op_id: _electroop_cek(s, o)))

    durumlar = {}
    kaynaklar = {}

    with concurrent.futures.ThreadPoolExecutor(max_workers=10) as havuz:
        gelecek = {havuz.submit(fn): (op_id, ad) for op_id, ad, fn in gorevler}
        for fut in concurrent.futures.as_completed(gelecek):
            op_id, ad = gelecek[fut]
            try:
                d, oz = fut.result()
                durumlar.update(d)
                kaynaklar[op_id] = oz
                if not sessiz:
                    if oz.get('canliSoket'):
                        print(f'  {ad:14s}: {oz["istasyon"]:4d} istasyon (boş:{oz["bos"]:4d} dolu:{oz["dolu"]:3d} arızalı:{oz["arizali"]:2d})')
                    else:
                        ek = oz.get('bakimda', oz.get('kisitli', 0))
                        print(f'  {ad:14s}: {oz["istasyon"]:4d} istasyon ({ek} bakım/kısıtlı)')
            except Exception as e:
                kaynaklar[op_id] = {'hata': str(e)[:80]}
                if not sessiz:
                    print(f'  UYARI {ad}: {e}')

    if not durumlar:
        raise SystemExit('Hiçbir canlı soket kaynağından veri alınamadı; mevcut dosya korunuyor.')

    eslenen, ek = _istasyon_indeksi_olustur(durumlar)
    paket = {
        'v': 1,
        'guncelleme': datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
        'kaynaklar': kaynaklar,
        'durumlar': eslenen,
    }

    metin = json.dumps(paket, ensure_ascii=False, separators=(',', ':'))
    hedefler = [
        os.path.join(KOK, 'soket_durum.json'),
        os.path.join(KOK, 'src', 'data', 'soketDurum.json'),
    ]
    for yol in hedefler:
        os.makedirs(os.path.dirname(yol), exist_ok=True)
        gecici = yol + '.tmp'
        with open(gecici, 'w', encoding='utf-8') as f:
            f.write(metin)
        os.replace(gecici, yol)

    canli_ist = sum(1 for v in eslenen.values() if v.get('d') in ('b', 'u', 'a'))
    if not sessiz:
        print(
            f'OK soket_durum.json: {len(eslenen)} kayıt ({canli_ist} canlı soket, +{ek} eşleme) '
            f'· {len(metin) / 1024:.1f} KB · {time.time() - t0:.1f} sn'
        )
    return paket


def main():
    p = argparse.ArgumentParser(description='OtoYakıt canlı EV soket durumu yoklayıcısı (20+ ağ)')
    p.add_argument('--sessiz', action='store_true', help='Çıktıyı bastır (zamanlanmış görev için)')
    p.add_argument('--dongu', type=int, default=0, help='Saniye cinsinden sürekli yoklama aralığı (ör. 180)')
    args = p.parse_args()

    if args.dongu > 0:
        aralik = max(60, args.dongu)
        while True:
            try:
                calistir(sessiz=args.sessiz)
            except Exception as e:
                if not args.sessiz:
                    print(f'HATA: {e}', file=sys.stderr)
            time.sleep(aralik)
    else:
        calistir(sessiz=args.sessiz)


if __name__ == '__main__':
    main()
