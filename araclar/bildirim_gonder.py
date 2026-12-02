#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""OtoYakıt Push Bildirim Gönderici (Expo Push Service).

İki modu destekler:
  1. Akaryakıt (varsayılan): `tahmin.json` içinde yüksek güvenli zam/indirim
     sinyali oluştuğunda akaryakıt & hibrit abonelere tek seferlik uyarı gönderir.
  2. Şarj indirimi (`--sarj`): `sarj_degisimler.json` içinde fiyat düşüren EV
     operatörlerini kullanıcının il/ilçesindeki şarj istasyonlarıyla eşleştirir
     ve bölgesindeki indirimleri EV & hibrit abonelere bildirir.

Özellikler:
  * Aynı sinyal / indirim için tekrar bildirim göndermez (`son_bildirim.json`).
  * Türkiye saatiyle sessiz saatlerde (22:00 - 08:00) gönderim yapmaz.
  * 100'lü paketler hâlinde Expo Push API'ye yollar ve bilet hatalarını raporlar.

Kullanım:
  python araclar/bildirim_gonder.py --deneme
  python araclar/bildirim_gonder.py --sarj --deneme
"""
import json
import os
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone

import requests

EXPO_PUSH_URL = 'https://exp.host/--/api/v2/push/send'
TAHMIN_DOSYASI = 'tahmin.json'
SARJ_DEGISIM_DOSYASI = 'sarj_degisimler.json'
SARJ_ISTASYON_DOSYALARI = ('sarj_istasyonlari.json', os.path.join('src', 'data', 'sarjIstasyonlari.json'))
DURUM_DOSYASI = 'son_bildirim.json'
TR = timezone(timedelta(hours=3))

SARJ_TIP_AD = {
    'ac': 'AC',
    'dc_standart': 'DC Standart',
    'dc_hizli': 'DC Hızlı',
    'dc_ultra': 'DC Ultra',
}


def tr_fiyat(v):
    return f'{v:.2f}'.replace('.', ',')


def tokenlari_al():
    ham = os.environ.get('PUSH_TOKENS_JSON', '').strip()
    if ham:
        return json.loads(ham)
    url = os.environ.get('PUSH_TOKENS_URL', '').strip()
    if url:
        anahtar = os.environ.get('PUSH_API_SECRET', '').strip()
        baslik = {'Authorization': f'Bearer {anahtar}'} if anahtar else {}
        r = requests.get(url, headers=baslik, timeout=20)
        r.raise_for_status()
        return r.json()
    return []


def onceki_imzalar():
    try:
        with open(DURUM_DOSYASI, encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return {}


def imzalari_yaz(veri):
    with open(DURUM_DOSYASI, 'w', encoding='utf-8') as f:
        json.dump(veri, f, ensure_ascii=False, indent=1)


def expo_gonder(mesajlar):
    gonderilen = 0
    hatali = 0
    for i in range(0, len(mesajlar), 100):
        parca = mesajlar[i:i + 100]
        r = requests.post(
            EXPO_PUSH_URL,
            json=parca,
            headers={'Accept': 'application/json', 'Content-Type': 'application/json'},
            timeout=30,
        )
        r.raise_for_status()
        yanit = r.json() if r.content else {}
        biletler = yanit.get('data') if isinstance(yanit, dict) else None
        if isinstance(biletler, list):
            for idx, bilet in enumerate(biletler):
                if isinstance(bilet, dict) and bilet.get('status') == 'error':
                    hatali += 1
                    print(f'Push bileti hatası ({parca[idx]["to"][:28]}...): {bilet.get("message")}')
                else:
                    gonderilen += 1
        else:
            gonderilen += len(parca)
    return gonderilen, hatali


def mesaj_olustur(yakit, veri, depo=50):
    ad = 'Motorinde' if yakit == 'motorin' else 'Benzinde'
    yon = veri.get('yon')
    tutar = veri.get('tutar')
    tutar_str = f'{tr_fiyat(tutar)} ₺ ' if isinstance(tutar, (int, float)) and tutar > 0 else ''
    depo_fark = round(tutar * depo) if isinstance(tutar, (int, float)) and tutar > 0 else None

    if yon == 'zam':
        baslik = f'Bu akşam doldur · {ad} zam bekleniyor'
        govde = f'Yaklaşık +{tutar_str}zam öngörülüyor.'
        if depo_fark:
            govde += f' {depo} L depoda ~{depo_fark} ₺ tasarruf için bu akşam al.'
    else:
        baslik = f'İndirim sinyali · {ad} düşüş bekleniyor'
        govde = f'Yaklaşık -{tutar_str}indirim öngörülüyor.'
        if depo_fark:
            govde += f' Acil değilse bekleyip ~{depo_fark} ₺ tasarruf edebilirsin.'
    return baslik, govde


def sarj_bolge_haritasi():
    """Her EV operatörünün hangi il ve ilçede kaç istasyonu olduğunu çıkarır."""
    op_il = defaultdict(lambda: defaultdict(int))
    op_ilce = defaultdict(lambda: defaultdict(int))
    for yol in SARJ_ISTASYON_DOSYALARI:
        if not os.path.exists(yol):
            continue
        try:
            d = json.load(open(yol, encoding='utf-8'))
            ops, iller, ilceler = d.get('o') or [], d.get('il') or [], d.get('ilce') or []
            for satir in d.get('i') or []:
                oi, ili, ilcei = satir[2], satir[3], satir[4]
                if oi < 0 or oi >= len(ops) or ili < 0 or ili >= len(iller):
                    continue
                op_id = ops[oi]
                il = iller[ili]
                op_il[op_id][il] += 1
                if 0 <= ilcei < len(ilceler):
                    op_ilce[op_id][(il, ilceler[ilcei])] += 1
            break
        except Exception:
            continue
    return op_il, op_ilce


def yakit_bildirimleri(deneme, oncekiler):
    if not os.path.exists(TAHMIN_DOSYASI):
        print(f'{TAHMIN_DOSYASI} bulunamadı.')
        return 0

    with open(TAHMIN_DOSYASI, encoding='utf-8') as f:
        tahmin = json.load(f)

    gonderilecek_urunler = {}
    for yakit in ('motorin', 'benzin'):
        t = tahmin.get(yakit)
        if not t or t.get('guven') != 'yuksek' or t.get('yon') not in ('zam', 'indirim'):
            continue
        imza = f"{t.get('yon')}_{t.get('son_degisim')}_{t.get('tutar')}"
        if oncekiler.get(yakit) == imza and not deneme:
            continue
        gonderilecek_urunler[yakit] = (t, imza)

    if not gonderilecek_urunler:
        print('Gönderilecek yeni yüksek güvenli akaryakıt sinyali yok.')
        return 0

    if deneme:
        for yakit, (t, imza) in gonderilecek_urunler.items():
            b, g = mesaj_olustur(yakit, t, 50)
            print(f'[DENEME AKARYAKIT] {yakit} ({imza}):\n  Başlık: {b}\n  Gövde : {g}')
        return 0

    aboneler = tokenlari_al()
    if not aboneler:
        print('Kayıtlı push token yok (PUSH_TOKENS_JSON / PUSH_TOKENS_URL tanımlı değil).')
        return 0

    mesajlar = []
    for abone in aboneler:
        if abone.get('aracTipi') == 'elektrik':
            continue
        token = abone.get('token')
        yakit = abone.get('yakit', 'motorin')
        depo = int(abone.get('depo', 50) or 50)
        if not token or yakit not in gonderilecek_urunler:
            continue
        t, _ = gonderilecek_urunler[yakit]
        if t['yon'] == 'zam' and abone.get('zam') is False:
            continue
        if t['yon'] == 'indirim' and abone.get('indirim') is False:
            continue
        baslik, govde = mesaj_olustur(yakit, t, depo)
        mesajlar.append({
            'to': token,
            'title': baslik,
            'body': govde,
            'sound': 'default',
            'channelId': 'zam-uyarisi',
            'data': {'yakit': yakit, 'yon': t['yon']},
        })

    gonderilen, hatali = expo_gonder(mesajlar)
    for yakit, (_, imza) in gonderilecek_urunler.items():
        oncekiler[yakit] = imza
    imzalari_yaz(oncekiler)
    print(f'Tamam (akaryakıt): {gonderilen} push bildirimi gönderildi' + (f', {hatali} hata.' if hatali else '.'))
    return 0


def sarj_bildirimleri(deneme, oncekiler):
    if not os.path.exists(SARJ_DEGISIM_DOSYASI):
        print(f'{SARJ_DEGISIM_DOSYASI} bulunamadı.')
        return 0

    with open(SARJ_DEGISIM_DOSYASI, encoding='utf-8') as f:
        veri = json.load(f)

    esik = (datetime.now(TR) - timedelta(hours=48)).strftime('%Y-%m-%d')
    gonderilen_set = set(oncekiler.get('sarj_idler') or [])
    indirimler = [
        d for d in (veri.get('degisimler') or [])
        if d.get('yon') == 'indirim'
        and (d.get('tarih') or '') >= esik
        and (deneme or d.get('id') not in gonderilen_set)
    ]

    if not indirimler:
        print('Gönderilecek yeni EV şarj indirimi / kampanya yok.')
        return 0

    op_il, op_ilce = sarj_bolge_haritasi()

    if deneme:
        for d in indirimler[:5]:
            tip_ad = SARJ_TIP_AD.get(d.get('tip'), 'Şarj')
            il_say = len(op_il.get(d.get('operatorId'), {}))
            print(
                f'[DENEME ŞARJ] {d.get("operatorAd")} ({tip_ad}): '
                f'{tr_fiyat(d["eski"])} -> {tr_fiyat(d["yeni"])} ₺/kWh ({d.get("yuzde")}%) · {il_say} ilde istasyon'
            )
        return 0

    aboneler = tokenlari_al()
    if not aboneler:
        print('Kayıtlı push token yok (EV şarj bildirimi atlandı).')
        return 0

    mesajlar = []
    for abone in aboneler:
        if abone.get('aracTipi') not in ('elektrik', 'hibrit'):
            continue
        if abone.get('sarjIndirim') is False:
            continue
        token = abone.get('token')
        if not token:
            continue
        sehir = (abone.get('sehir') or '').strip().lower()
        ilce = (abone.get('ilce') or '').strip().lower()

        uygun = []
        for d in indirimler:
            op_id = d.get('operatorId')
            ilce_say = op_ilce[op_id].get((sehir, ilce), 0) if (sehir and ilce) else 0
            il_say = op_il[op_id].get(sehir, 0) if sehir else 0
            if sehir and il_say == 0:
                continue
            uygun.append((ilce_say, il_say, abs(d.get('fark') or 0), d))

        if not uygun:
            continue
        uygun.sort(key=lambda t: (t[0] > 0, t[2]), reverse=True)
        ilce_say, il_say, _, en_iyi = uygun[0]
        tip_ad = SARJ_TIP_AD.get(en_iyi.get('tip'), 'Şarj')
        yuzde = abs(round(en_iyi.get('yuzde') or 0))
        bolge_ek = (
            f' İlçende {ilce_say} istasyonu var.' if ilce_say > 0
            else (f' İlinde {il_say} istasyonu var.' if il_say > 0 else '')
        )
        baslik = f'Şarj İndirimi · {en_iyi["operatorAd"]}' + (f' %{yuzde} düşürdü' if yuzde >= 1 else ' fiyat düşürdü')
        govde = (
            f'{tip_ad}: {tr_fiyat(en_iyi["eski"])} ₺ → {tr_fiyat(en_iyi["yeni"])} ₺/kWh '
            f'(-{tr_fiyat(abs(en_iyi["fark"]))} ₺).{bolge_ek}'
        )
        if len(uygun) > 1:
            govde += f' (+{len(uygun) - 1} ağ daha indirim yaptı)'

        mesajlar.append({
            'to': token,
            'title': baslik,
            'body': govde,
            'sound': 'default',
            'channelId': 'sarj-bilgi',
            'data': {'tip': 'sarj_indirim', 'operatorId': en_iyi['operatorId']},
        })

    gonderilen, hatali = expo_gonder(mesajlar)
    for d in indirimler:
        if d.get('id'):
            gonderilen_set.add(d['id'])
    oncekiler['sarj_idler'] = sorted(gonderilen_set)[-120:]
    imzalari_yaz(oncekiler)
    print(f'Tamam (EV şarj): {gonderilen} push bildirimi gönderildi' + (f', {hatali} hata.' if hatali else '.'))
    return 0


def main(argv):
    deneme = '--deneme' in argv
    sarj_modu = '--sarj' in argv
    hepsi = '--hepsi' in argv
    simdi_tr = datetime.now(TR)
    if not deneme and (simdi_tr.hour >= 22 or simdi_tr.hour < 8):
        print(f'Sessiz saat ({simdi_tr.strftime("%H:%M")} TR); bildirim erteleniyor.')
        return 0

    oncekiler = onceki_imzalar()
    if hepsi:
        yakit_bildirimleri(deneme, oncekiler)
        return sarj_bildirimleri(deneme, oncekiler)
    if sarj_modu:
        return sarj_bildirimleri(deneme, oncekiler)
    return yakit_bildirimleri(deneme, oncekiler)


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
