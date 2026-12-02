# -*- coding: utf-8 -*-
"""OtoYakıt Elektrikli Araç (EV) Şarj Tarife Botu.

sarjfiyat.net/api/prices kaynağından Türkiye'deki EV şarj operatörlerinin
AC, DC Standart, DC Hızlı ve DC Ultra (TL/kWh, KDV dahil) tarifelerini çeker
ve standart JSON çıktılarını üretir.

Güvenlik kuralları:
  * En az 15 operatör ve en az 10 fiyatlı satır dönmezse mevcut çıktı
    dosyalarına DOKUNULMAZ ve betik hata kodu (1) ile çıkar.
  * Atomik dosya yazımı (*.tmp -> os.replace) ile yarı yazılmış bozuk JSON önlenir.
  * Bağımlılık yok — yalnızca Python 3 standart kütüphanesi.

Kullanım:
    python sarj_botu.py                          # sarj-fiyatlar.json'ı günceller
    python sarj_botu.py --uygulama               # sarj-fiyatlar.json + src/data/sarjTarifeleri.json
    python sarj_botu.py --sessiz                 # zamanlanmış görev için sessiz çalışma
    python sarj_botu.py --yedek yol/dosya.json   # API erişilemezse yedek JSON'dan dönüştür
"""
import hashlib
import json
import os
import re
import sys
import time
import urllib.request
from datetime import datetime, timedelta, timezone

try:
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    sys.stderr.reconfigure(encoding='utf-8', errors='replace')
except Exception:
    pass

KOK = os.path.dirname(os.path.abspath(__file__))
API_URL = 'https://sarjfiyat.net/api/prices'
SARJHARITASI_URL = 'https://sarjharitasi.tr/harita/'
USER_AGENT = 'OtoYakit-SarjBot/1.1 (+https://github.com/kakmese/mazot-bot)'
TR_TZ = timezone(timedelta(hours=3))

KOK_CIKTI = os.path.join(KOK, 'sarj-fiyatlar.json')
UYGULAMA_CIKTI = os.path.join(KOK, 'src', 'data', 'sarjTarifeleri.json')
GECMIS_CIKTI = os.path.join(KOK, 'sarj_gecmis.json')
UYGULAMA_GECMIS = os.path.join(KOK, 'src', 'data', 'sarjGecmis.json')
DEGISIM_CIKTI = os.path.join(KOK, 'sarj_degisimler.json')
UYGULAMA_DEGISIM = os.path.join(KOK, 'src', 'data', 'sarjDegisimler.json')

KATMANLAR = ('ac', 'dc_standart', 'dc_hizli', 'dc_ultra')
GECMIS_GUN = 30
DEGISIM_GUN = 7
DEGISIM_ESIK = 0.05  # en az 5 kuruş/kWh değişiklikleri kaydet

MIN_OPERATOR = 15
MIN_FIYATLI = 10
MIN_FIYAT = 0.5
MAX_FIYAT = 100.0

# Bilinen EV şarj operatörlerinin kurumsal meta bilgileri (kısaltma, renk, tipik max kW, soketler)
OPERATOR_META = {
    'trugo':      {'kisa': 'TR', 'renk': '#008B9A', 'maxKw': 300, 'soketler': ['CCS2', 'Type2']},
    'esarj':      {'kisa': 'EŞ', 'renk': '#3949AB', 'maxKw': 180, 'soketler': ['CCS2', 'Type2', 'CHAdeMO']},
    'zes':        {'kisa': 'ZS', 'renk': '#004B87', 'maxKw': 180, 'soketler': ['CCS2', 'Type2', 'CHAdeMO']},
    'sharz':      {'kisa': 'SH', 'renk': '#1A233A', 'maxKw': 180, 'soketler': ['CCS2', 'Type2', 'CHAdeMO']},
    'voltrun':    {'kisa': 'VR', 'renk': '#1E88E5', 'maxKw': 180, 'soketler': ['CCS2', 'Type2', 'CHAdeMO']},
    'astor':      {'kisa': 'AS', 'renk': '#1B5E20', 'maxKw': 240, 'soketler': ['CCS2', 'Type2']},
    'wat':        {'kisa': 'WT', 'renk': '#111111', 'maxKw': 180, 'soketler': ['CCS2', 'Type2']},
    'aksa':       {'kisa': 'AK', 'renk': '#005BAC', 'maxKw': 180, 'soketler': ['CCS2', 'Type2']},
    'shell':      {'kisa': 'SR', 'renk': '#DD1D21', 'maxKw': 180, 'soketler': ['CCS2', 'Type2', 'CHAdeMO']},
    'po':         {'kisa': 'PO', 'renk': '#C62828', 'maxKw': 180, 'soketler': ['CCS2', 'Type2']},
    'otopriz':    {'kisa': 'OP', 'renk': '#101B3B', 'maxKw': 120, 'soketler': ['CCS2', 'Type2']},
    'tuncmatik':  {'kisa': 'TM', 'renk': '#F26522', 'maxKw': 120, 'soketler': ['CCS2', 'Type2']},
    'beefull':    {'kisa': 'BF', 'renk': '#F57C00', 'maxKw': 180, 'soketler': ['CCS2', 'Type2']},
    'evbee':      {'kisa': 'EB', 'renk': '#F59E0B', 'maxKw': 120, 'soketler': ['CCS2', 'Type2']},
    'otojet':     {'kisa': 'OJ', 'renk': '#00838F', 'maxKw': 180, 'soketler': ['CCS2', 'Type2']},
    'volti':      {'kisa': 'VL', 'renk': '#0077B6', 'maxKw': 120, 'soketler': ['CCS2', 'Type2']},
    'elaris':     {'kisa': 'EL', 'renk': '#9B112B', 'maxKw': 180, 'soketler': ['CCS2', 'Type2']},
    'enyakit':    {'kisa': 'EY', 'renk': '#D32F2F', 'maxKw': 120, 'soketler': ['CCS2', 'Type2']},
    '5sarj':      {'kisa': '5Ş', 'renk': '#E65100', 'maxKw': 120, 'soketler': ['CCS2', 'Type2']},
    'onlife':     {'kisa': 'OL', 'renk': '#4CAF50', 'maxKw': 180, 'soketler': ['CCS2', 'Type2']},
    'miggo':      {'kisa': 'MG', 'renk': '#0D3B2E', 'maxKw': 120, 'soketler': ['CCS2', 'Type2']},
    'lumicle':    {'kisa': 'LM', 'renk': '#2E7D32', 'maxKw': 120, 'soketler': ['CCS2', 'Type2']},
    'gioev':      {'kisa': 'GI', 'renk': '#0B4F6C', 'maxKw': 240, 'soketler': ['CCS2', 'Type2']},
    'oncharge':   {'kisa': 'OC', 'renk': '#5E2B86', 'maxKw': 180, 'soketler': ['CCS2', 'Type2']},
    'ovolt':      {'kisa': 'OV', 'renk': '#0066B3', 'maxKw': 180, 'soketler': ['CCS2', 'Type2']},
    'sarjon':     {'kisa': 'ŞJ', 'renk': '#2E7D32', 'maxKw': 120, 'soketler': ['CCS2', 'Type2']},
    'ecobox':     {'kisa': 'EX', 'renk': '#388E3C', 'maxKw': 120, 'soketler': ['CCS2', 'Type2']},
    'geldol':     {'kisa': 'GD', 'renk': '#1D34B8', 'maxKw': 120, 'soketler': ['CCS2', 'Type2']},
    'oniz':       {'kisa': 'ÖN', 'renk': '#0088A8', 'maxKw': 120, 'soketler': ['CCS2', 'Type2']},
    'mypower':    {'kisa': 'MP', 'renk': '#1E6BFF', 'maxKw': 120, 'soketler': ['CCS2', 'Type2']},
    'rhg':        {'kisa': 'RH', 'renk': '#00796B', 'maxKw': 120, 'soketler': ['CCS2', 'Type2']},
    'epsis':      {'kisa': 'EP', 'renk': '#00695C', 'maxKw': 120, 'soketler': ['CCS2', 'Type2']},
    'arsima':     {'kisa': 'AR', 'renk': '#008F4C', 'maxKw': 120, 'soketler': ['CCS2', 'Type2']},
    'fortis':     {'kisa': 'FT', 'renk': '#007EA7', 'maxKw': 120, 'soketler': ['CCS2', 'Type2']},
    'multiforce': {'kisa': 'MF', 'renk': '#37474F', 'maxKw': 120, 'soketler': ['CCS2', 'Type2']},
    'wattarya':   {'kisa': 'WA', 'renk': '#0D47A1', 'maxKw': 120, 'soketler': ['CCS2', 'Type2']},
    'dcharge':    {'kisa': 'DC', 'renk': '#009688', 'maxKw': 120, 'soketler': ['CCS2', 'Type2']},
    'santa':      {'kisa': 'SA', 'renk': '#3E2753', 'maxKw': 120, 'soketler': ['CCS2', 'Type2']},
    'mywest':     {'kisa': 'MW', 'renk': '#0D47A1', 'maxKw': 120, 'soketler': ['CCS2', 'Type2']},
    'wisecar':    {'kisa': 'WC', 'renk': '#009640', 'maxKw': 120, 'soketler': ['CCS2', 'Type2']},
    'cvcharging': {'kisa': 'CV', 'renk': '#00A651', 'maxKw': 180, 'soketler': ['CCS2', 'Type2']},
    'tesla':      {'kisa': 'TS', 'renk': '#C62828', 'maxKw': 250, 'soketler': ['CCS2']},
}

AD_TO_SLUG = {
    'trugo': 'trugo',
    'esarj': 'esarj',
    'zes': 'zes',
    'sharz.net': 'sharz',
    'sharz': 'sharz',
    'voltrun': 'voltrun',
    'astor sarj': 'astor',
    'astor': 'astor',
    'wat mobilite': 'wat',
    'wat': 'wat',
    'aksa sarj': 'aksa',
    'aksa': 'aksa',
    'shell recharge': 'shell',
    'shell': 'shell',
    'po e-power': 'po',
    'epower': 'po',
    'otopriz': 'otopriz',
    'tuncmatik charge': 'tuncmatik',
    'tuncmatik': 'tuncmatik',
    'beefull': 'beefull',
    'ev-bee': 'evbee',
    'evbee': 'evbee',
    'oto-jet': 'otojet',
    'otojet': 'otojet',
    'volti': 'volti',
    'elaris': 'elaris',
    'enyakit': 'enyakit',
    '5sarj': '5sarj',
    'onlife charge': 'onlife',
    'onlife': 'onlife',
    'miggo': 'miggo',
    'lumicle': 'lumicle',
    'gio ev': 'gioev',
    'gioev': 'gioev',
    'oncharge': 'oncharge',
    'ovolt': 'ovolt',
    'sarjon': 'sarjon',
    'ecobox': 'ecobox',
    'geldol': 'geldol',
    'oniz': 'oniz',
    'mypower sarj': 'mypower',
    'mypower': 'mypower',
    'rhg enerturk': 'rhg',
    'rhg': 'rhg',
    'enerturk': 'rhg',
    'epsis': 'epsis',
    'arsima energy': 'arsima',
    'arsima': 'arsima',
    'fortis': 'fortis',
    'multiforce': 'multiforce',
    'wattarya': 'wattarya',
    'dcharge': 'dcharge',
    'santa': 'santa',
    'mywest': 'mywest',
    'wisecar': 'wisecar',
    'cv': 'cvcharging',
    'cv charging': 'cvcharging',
    'charging vehicles cv': 'cvcharging',
}

YEDEK_RENKLER = [
    '#0B667A', '#1565C0', '#2E7D32', '#00695C', '#283593',
    '#6A1B9A', '#D84315', '#00838F', '#37474F', '#C62828',
]


def _ascii_kucuk(metin):
    t = str(metin or '').replace('İ', 'i').replace('I', 'ı').lower()
    for a, b in (('ç', 'c'), ('ğ', 'g'), ('ı', 'i'), ('ö', 'o'), ('ş', 's'), ('ü', 'u'),
                 ('â', 'a'), ('î', 'i'), ('û', 'u')):
        t = t.replace(a, b)
    return t.strip()


def slug_uret(ad, api_slug=None):
    if api_slug:
        s = re.sub(r'[^a-z0-9]+', '', _ascii_kucuk(api_slug))
        if s:
            return s
    norm = _ascii_kucuk(ad)
    if norm in AD_TO_SLUG:
        return AD_TO_SLUG[norm]
    return re.sub(r'[^a-z0-9]+', '', norm) or 'op'


def kisa_uret(ad):
    parcalar = [p for p in re.split(r'[\s\-_.]+', (ad or '').strip()) if p]
    if len(parcalar) >= 2:
        ham = parcalar[0][0] + parcalar[1][0]
    else:
        ham = (ad or 'EV')[:2]
    return ham.replace('i', 'İ').replace('ı', 'I').upper()


def renk_uret(op_id):
    h = int(hashlib.md5(op_id.encode('utf-8')).hexdigest(), 16)
    return YEDEK_RENKLER[h % len(YEDEK_RENKLER)]


def fiyat_temizle(deger):
    if isinstance(deger, bool) or not isinstance(deger, (int, float)):
        return None
    if not (MIN_FIYAT <= deger <= MAX_FIYAT):
        return None
    return round(float(deger), 2)


def apiden_getir(deneme=3):
    son_hata = None
    for i in range(deneme):
        try:
            istek = urllib.request.Request(
                API_URL,
                headers={
                    'User-Agent': USER_AGENT,
                    'Accept': 'application/json',
                },
            )
            with urllib.request.urlopen(istek, timeout=30) as cevap:
                if cevap.status != 200:
                    raise RuntimeError(f'HTTP {cevap.status}')
                return json.loads(cevap.read().decode('utf-8'))
        except Exception as hata:
            son_hata = hata
            if i < deneme - 1:
                time.sleep(2 ** (i + 1))
    raise RuntimeError(f'API erişilemedi ({deneme} deneme): {son_hata}')


def duzenle(ham, simdi=None):
    """API (rows) veya eski sarj-fiyatlar.json (operatorler) biçimini standart biçime çevirir."""
    simdi = simdi or datetime.now(TR_TZ)
    tarih_kisa = simdi.strftime('%d.%m.%Y')

    if isinstance(ham, dict) and 'rows' in ham:
        satirlar = ham.get('rows') or []
        kaynak_tip = 'api'
    elif isinstance(ham, dict) and 'operatorler' in ham:
        satirlar = ham.get('operatorler') or []
        kaynak_tip = 'yedek'
    else:
        raise ValueError('Tanınmayan veri yapısı (rows veya operatorler alanı yok).')

    operatorler = []
    gorulen = set()
    for satir in satirlar:
        if not isinstance(satir, dict):
            continue
        if kaynak_tip == 'api':
            ad = (satir.get('name') or '').strip()
            adres = (satir.get('url') or '').strip() or None
            op_id = slug_uret(ad, satir.get('slug'))
            ac = fiyat_temizle(satir.get('ac'))
            dc_std = fiyat_temizle(satir.get('dcStd'))
            dc_fast = fiyat_temizle(satir.get('dcFast'))
            dc_ultra = fiyat_temizle(satir.get('dcUltra'))
        else:
            ad = (satir.get('ad') or satir.get('operator') or '').strip()
            adres = (satir.get('adres') or '').strip() or None
            op_id = slug_uret(ad, satir.get('id'))
            ac = fiyat_temizle(satir.get('ac'))
            dc_std = fiyat_temizle(satir.get('dc_standart'))
            dc_fast = fiyat_temizle(satir.get('dc_hizli'))
            dc_ultra = fiyat_temizle(satir.get('dc_ultra'))

        if not ad or op_id in gorulen:
            continue
        gorulen.add(op_id)

        meta = OPERATOR_META.get(op_id, {})
        # Uygulamanın mevcut 3 kademeli (ac / dc / dcYuksek) görünümüyle tam uyumluluk:
        dc = dc_std if dc_std is not None else (dc_fast if dc_fast is not None else dc_ultra)
        dc_yuksek = dc_fast if dc_fast is not None else dc_ultra

        # maxKw türetimi
        if 'maxKw' in meta:
            max_kw = meta['maxKw']
        elif dc_ultra is not None:
            max_kw = 240
        elif dc_fast is not None:
            max_kw = 180
        elif dc_std is not None:
            max_kw = 60
        else:
            max_kw = 22

        operatorler.append({
            'id': op_id,
            'ad': ad,
            'adres': adres,
            'kisa': meta.get('kisa') or kisa_uret(ad),
            'renk': meta.get('renk') or renk_uret(op_id),
            'ac': ac,
            'dc_standart': dc_std,
            'dc_hizli': dc_fast,
            'dc_ultra': dc_ultra,
            'dc': dc,
            'dcYuksek': dc_yuksek,
            'maxKw': max_kw,
            'soketler': list(meta.get('soketler') or ['CCS2', 'Type2']),
            'tarih': tarih_kisa,
        })

    def en_ucuz(anahtar):
        degerler = [o[anahtar] for o in operatorler if isinstance(o.get(anahtar), (int, float))]
        return min(degerler) if degerler else None

    return {
        'v': 1,
        'ornekVeri': False,
        'guncelleme': simdi.strftime('%d.%m.%Y %H:%M'),
        'guncelleme_iso': simdi.isoformat(),
        'kaynak': 'sarjfiyat.net (operatör ilan fiyatları, TL/kWh, KDV dahil)',
        'not': 'Fiyatlar ülke/operatör genelidir; üye olmayan kullanıcıya en fazla %25 fark uygulanabilir. Lokasyona göre değişebilir.',
        'en_ucuz': {
            'ac': en_ucuz('ac'),
            'dc_standart': en_ucuz('dc_standart'),
            'dc_hizli': en_ucuz('dc_hizli'),
            'dc_ultra': en_ucuz('dc_ultra'),
        },
        'operatorler': operatorler,
    }


def sarjharitasi_fiyatlari_getir():
    """sarjharitasi.tr üzerinden 150+ EPDK lisanslı ağın AC/DC tarifelerini çeker (ek zenginleştirme)."""
    try:
        istek = urllib.request.Request(
            SARJHARITASI_URL,
            headers={'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36'},
        )
        with urllib.request.urlopen(istek, timeout=25) as cevap:
            if cevap.status != 200:
                return {}, {}
            html = cevap.read().decode('utf-8', 'ignore')
        mp = re.search(r'window\.brandPrices\s*=\s*(\{.*?\});', html, re.S)
        if not mp:
            return {}, {}
        fiyatlar = json.loads(mp.group(1))
        markalar = {}
        mm = re.search(r'window\.markalar\s*=\s*(\[.*?\]);', html, re.S)
        if mm:
            for m in json.loads(mm.group(1)):
                if isinstance(m, dict) and m.get('code'):
                    markalar[m['code']] = (m.get('brandName') or m['code']).strip()
        return fiyatlar, markalar
    except Exception:
        return {}, {}


def epdk_zenginlestir(veri, fiyatlar, markalar, simdi):
    """sarjfiyat.net'te olmayan EPDK ağlarını (CV Charging, Powerşarj, Zeplin vb.) ekler ve eksikleri tamamlar."""
    if not fiyatlar:
        return veri
    tarih_kisa = simdi.strftime('%d.%m.%Y')
    ops = list(veri.get('operatorler') or [])
    op_harita = {o['id']: o for o in ops if o.get('id')}

    for kod, fd in fiyatlar.items():
        if not isinstance(fd, dict):
            continue
        ac = fiyat_temizle(fd.get('ACprice'))
        dc = fiyat_temizle(fd.get('DCprice'))
        if ac is None and dc is None:
            continue
        gorunen = markalar.get(kod) or kod
        norm_kod = _ascii_kucuk(kod)
        norm_ad = _ascii_kucuk(gorunen)
        kanonik = AD_TO_SLUG.get(norm_kod) or AD_TO_SLUG.get(norm_ad)

        if kanonik and kanonik in op_harita:
            mevcut = op_harita[kanonik]
            if mevcut.get('ac') is None and ac is not None:
                mevcut['ac'] = ac
            if mevcut.get('dc_standart') is None and dc is not None:
                mevcut['dc_standart'] = dc
            if mevcut.get('dc_hizli') is None and dc is not None:
                mevcut['dc_hizli'] = dc
            if mevcut.get('dc') is None and dc is not None:
                mevcut['dc'] = dc
            if mevcut.get('dcYuksek') is None and dc is not None:
                mevcut['dcYuksek'] = dc
            continue

        # Yeni EPDK operatörü: istasyon dosyasındaki opId ile birebir aynı id kullan
        op_id = kanonik or gorunen
        if op_id in op_harita:
            continue
        ad = 'CV Charging' if op_id == 'cvcharging' else gorunen
        meta = OPERATOR_META.get(op_id, {})
        yeni_op = {
            'id': op_id,
            'ad': ad,
            'adres': None,
            'kisa': meta.get('kisa') or kisa_uret(ad),
            'renk': meta.get('renk') or renk_uret(op_id),
            'ac': ac,
            'dc_standart': dc,
            'dc_hizli': dc,
            'dc_ultra': dc,
            'dc': dc,
            'dcYuksek': dc,
            'maxKw': meta.get('maxKw') or (180 if dc is not None else 22),
            'soketler': list(meta.get('soketler') or ['CCS2', 'Type2']),
            'tarih': tarih_kisa,
        }
        ops.append(yeni_op)
        op_harita[op_id] = yeni_op

    def en_ucuz(anahtar):
        degerler = [o[anahtar] for o in ops if isinstance(o.get(anahtar), (int, float))]
        return min(degerler) if degerler else None

    veri['operatorler'] = ops
    veri['kaynak'] = 'sarjfiyat.net + EPDK ağları (TL/kWh, KDV dahil)'
    veri['en_ucuz'] = {
        'ac': en_ucuz('ac'),
        'dc_standart': en_ucuz('dc_standart'),
        'dc_hizli': en_ucuz('dc_hizli'),
        'dc_ultra': en_ucuz('dc_ultra'),
    }
    return veri


def dogrula(veri):
    """Boş veya şüpheli veri koruması."""
    operatorler = veri.get('operatorler') or []
    if len(operatorler) < MIN_OPERATOR:
        return False, f'Yetersiz operatör sayısı: {len(operatorler)} < {MIN_OPERATOR}'
    fiyatli = sum(
        1 for o in operatorler
        if any(o.get(k) is not None for k in ('ac', 'dc_standart', 'dc_hizli', 'dc_ultra'))
    )
    if fiyatli < MIN_FIYATLI:
        return False, f'Yetersiz fiyatlı operatör sayısı: {fiyatli} < {MIN_FIYATLI}'
    return True, f'{len(operatorler)} operatör ({fiyatli} fiyatlı)'


def _json_oku(yol):
    try:
        if os.path.exists(yol):
            with open(yol, encoding='utf-8') as f:
                return json.load(f)
    except Exception:
        pass
    return None


def gecmis_guncelle(eski_gecmis, yeni_veri, simdi):
    """Son 30 günlük operatör + Türkiye ortalama şarj fiyat geçmişini günceller."""
    bugun = simdi.strftime('%Y-%m-%d')
    gecmis = eski_gecmis if isinstance(eski_gecmis, dict) and isinstance(eski_gecmis.get('gunler'), list) else {
        'v': 1,
        'gunler': [],
        'turkiye': {k: [] for k in KATMANLAR},
        'operatorler': {},
    }
    gunler = list(gecmis.get('gunler') or [])
    turkiye = {k: list((gecmis.get('turkiye') or {}).get(k) or []) for k in KATMANLAR}
    op_gecmis = {}
    for op_id, seri in (gecmis.get('operatorler') or {}).items():
        if isinstance(seri, dict):
            op_gecmis[op_id] = {k: list(seri.get(k) or []) for k in KATMANLAR}

    uzunluk = len(gunler)
    for k in KATMANLAR:
        if len(turkiye[k]) < uzunluk:
            turkiye[k] = [None] * (uzunluk - len(turkiye[k])) + turkiye[k]
        turkiye[k] = turkiye[k][-uzunluk:] if uzunluk else []
    for op_id, seri in op_gecmis.items():
        for k in KATMANLAR:
            if len(seri[k]) < uzunluk:
                seri[k] = [None] * (uzunluk - len(seri[k])) + seri[k]
            seri[k] = seri[k][-uzunluk:] if uzunluk else []

    ayni_gun = bool(gunler) and gunler[-1] == bugun
    if not ayni_gun:
        gunler.append(bugun)

    op_harita = {o['id']: o for o in yeni_veri.get('operatorler') or [] if o.get('id')}
    for k in KATMANLAR:
        degerler = [o[k] for o in op_harita.values() if isinstance(o.get(k), (int, float))]
        ort = round(sum(degerler) / len(degerler), 2) if degerler else None
        if ayni_gun and turkiye[k]:
            turkiye[k][-1] = ort
        else:
            turkiye[k].append(ort)

    yeni_uzunluk = len(gunler)
    for op_id in set(op_gecmis) | set(op_harita):
        seri = op_gecmis.setdefault(op_id, {k: [None] * (yeni_uzunluk - 1) for k in KATMANLAR})
        op = op_harita.get(op_id) or {}
        for k in KATMANLAR:
            val = op.get(k) if isinstance(op.get(k), (int, float)) else None
            if ayni_gun and len(seri[k]) == yeni_uzunluk:
                seri[k][-1] = val
            else:
                if len(seri[k]) < yeni_uzunluk - 1:
                    seri[k] = [None] * (yeni_uzunluk - 1 - len(seri[k])) + seri[k]
                seri[k].append(val)

    # Son GECMIS_GUN günle sınırla
    if len(gunler) > GECMIS_GUN:
        kes = len(gunler) - GECMIS_GUN
        gunler = gunler[kes:]
        for k in KATMANLAR:
            turkiye[k] = turkiye[k][kes:]
        for seri in op_gecmis.values():
            for k in KATMANLAR:
                seri[k] = seri[k][kes:]

    return {
        'v': 1,
        'guncelleme': simdi.strftime('%d.%m.%Y %H:%M'),
        'gunler': gunler,
        'turkiye': turkiye,
        'operatorler': op_gecmis,
    }


def degisimleri_tespit_et(onceki_veri, yeni_veri, eski_degisimler, simdi):
    """Önceki tarife anlık görüntüsüyle karşılaştırıp fiyat düşüş/artışlarını kaydeder."""
    bugun = simdi.strftime('%Y-%m-%d')
    tespit_iso = simdi.isoformat()
    esik_tarih = (simdi - timedelta(days=DEGISIM_GUN)).strftime('%Y-%m-%d')

    mevcut = []
    if isinstance(eski_degisimler, dict) and isinstance(eski_degisimler.get('degisimler'), list):
        for d in eski_degisimler['degisimler']:
            if isinstance(d, dict) and (d.get('tarih') or '') >= esik_tarih:
                mevcut.append(d)

    # Aynı gün aynı operatör+katman için tekrar kayıt açmak yerine güncelle
    anahtar_harita = {(d.get('operatorId'), d.get('tip'), d.get('tarih')): i for i, d in enumerate(mevcut)}

    onceki_ops = {}
    if isinstance(onceki_veri, dict) and isinstance(onceki_veri.get('operatorler'), list):
        for o in onceki_veri['operatorler']:
            if o.get('id'):
                onceki_ops[o['id']] = o

    yeni_sayi = 0
    for op in yeni_veri.get('operatorler') or []:
        op_id = op.get('id')
        eski_op = onceki_ops.get(op_id)
        if not op_id or not eski_op:
            continue
        for tip in KATMANLAR:
            yeni_f = op.get(tip)
            eski_f = eski_op.get(tip)
            if not (isinstance(yeni_f, (int, float)) and isinstance(eski_f, (int, float))):
                continue
            fark = round(yeni_f - eski_f, 2)
            if abs(fark) < DEGISIM_ESIK:
                continue
            yuzde = round((fark / eski_f) * 100, 1) if eski_f > 0 else 0.0
            kayit = {
                'id': f'{op_id}_{tip}_{bugun}_{yeni_f:.2f}',
                'operatorId': op_id,
                'operatorAd': op.get('ad') or op_id,
                'tip': tip,
                'eski': round(eski_f, 2),
                'yeni': round(yeni_f, 2),
                'fark': fark,
                'yuzde': yuzde,
                'yon': 'indirim' if fark < 0 else 'zam',
                'tarih': bugun,
                'tespitIso': tespit_iso,
            }
            k = (op_id, tip, bugun)
            if k in anahtar_harita:
                mevcut[anahtar_harita[k]] = kayit
            else:
                anahtar_harita[k] = len(mevcut)
                mevcut.append(kayit)
            yeni_sayi += 1

    # Önce en yeni, aynı gün içinde önce indirimler (en büyük düşüş en üstte)
    mevcut.sort(key=lambda d: (d.get('tarih') or '', 1 if d.get('yon') == 'indirim' else 0, -(d.get('fark') or 0)), reverse=True)

    return {
        'v': 1,
        'guncelleme': simdi.strftime('%d.%m.%Y %H:%M'),
        'guncelleme_iso': tespit_iso,
        'degisimler': mevcut[:60],
    }, yeni_sayi


def atomik_yaz(yol, veri, sikisik=False):
    klasor = os.path.dirname(os.path.abspath(yol))
    os.makedirs(klasor, exist_ok=True)
    gecici = f'{yol}.tmp'
    with open(gecici, 'w', encoding='utf-8') as f:
        if sikisik:
            json.dump(veri, f, ensure_ascii=False, separators=(',', ':'))
        else:
            json.dump(veri, f, ensure_ascii=False, indent=2)
            f.write('\n')
    os.replace(gecici, yol)


def main():
    args = sys.argv[1:]
    sessiz = '--sessiz' in args
    uygulama = '--uygulama' in args
    yedek_yol = None
    if '--yedek' in args:
        idx = args.index('--yedek')
        if idx + 1 >= len(args):
            print('HATA: --yedek parametresi dosya yolu bekler.', file=sys.stderr)
            sys.exit(2)
        yedek_yol = args[idx + 1]

    ham = None
    kaynak_not = 'canlı API'
    try:
        ham = apiden_getir()
    except Exception as hata:
        if yedek_yol and os.path.exists(yedek_yol):
            print(f'UYARI: Canlı API başarısız ({hata}), yedek dosya kullanılıyor: {yedek_yol}', file=sys.stderr)
            with open(yedek_yol, encoding='utf-8') as f:
                ham = json.load(f)
            kaynak_not = f'yedek ({yedek_yol})'
        else:
            print(f'HATA: Şarj fiyatları çekilemedi; mevcut dosyalara dokunulmadı. ({hata})', file=sys.stderr)
            sys.exit(1)

    simdi = datetime.now(TR_TZ)
    try:
        veri = duzenle(ham, simdi=simdi)
        sh_fiyatlar, sh_markalar = sarjharitasi_fiyatlari_getir()
        veri = epdk_zenginlestir(veri, sh_fiyatlar, sh_markalar, simdi)
    except Exception as hata:
        print(f'HATA: Veri işlenemedi; mevcut dosyalara dokunulmadı. ({hata})', file=sys.stderr)
        sys.exit(1)

    gecerli, ozet = dogrula(veri)
    if not gecerli:
        print(f'HATA: Boş/eksik veri koruması devreye girdi ({ozet}); mevcut dosyalara dokunulmadı.', file=sys.stderr)
        sys.exit(1)

    onceki_veri = _json_oku(KOK_CIKTI) or _json_oku(UYGULAMA_CIKTI)
    eski_gecmis = _json_oku(GECMIS_CIKTI) or _json_oku(UYGULAMA_GECMIS)
    eski_degisim = _json_oku(DEGISIM_CIKTI) or _json_oku(UYGULAMA_DEGISIM)

    yeni_gecmis = gecmis_guncelle(eski_gecmis, veri, simdi)
    yeni_degisim, yeni_degisim_sayi = degisimleri_tespit_et(onceki_veri, veri, eski_degisim, simdi)

    hedefler = [KOK_CIKTI]
    gecmis_hedefler = [GECMIS_CIKTI]
    degisim_hedefler = [DEGISIM_CIKTI]
    if uygulama:
        hedefler.append(UYGULAMA_CIKTI)
        gecmis_hedefler.append(UYGULAMA_GECMIS)
        degisim_hedefler.append(UYGULAMA_DEGISIM)

    for yol in hedefler:
        atomik_yaz(yol, veri)
    for yol in gecmis_hedefler:
        atomik_yaz(yol, yeni_gecmis, sikisik=True)
    for yol in degisim_hedefler:
        atomik_yaz(yol, yeni_degisim)

    if not sessiz:
        u = veri['en_ucuz']
        print(f'Tamam ({kaynak_not}): {ozet}')
        print(f'  En ucuz -> AC: {u["ac"]} | DC Std: {u["dc_standart"]} | DC Hızlı: {u["dc_hizli"]} | DC Ultra: {u["dc_ultra"]} TL/kWh')
        print(f'  Geçmiş: {len(yeni_gecmis["gunler"])} gün | Tespit edilen yeni değişim: {yeni_degisim_sayi} (son 7 gün toplam: {len(yeni_degisim["degisimler"])})')
        for yol in hedefler + gecmis_hedefler + degisim_hedefler:
            print(f'  Yazıldı: {yol} ({os.path.getsize(yol):,} B)')


if __name__ == '__main__':
    main()
