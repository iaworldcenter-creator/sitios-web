#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
recuperar_imagenes_reales_catalogo.py
Auditoría integral y recuperación masiva de imágenes reales para TODOS los SKUs
del catálogo VECTEC + Intcomex (~19,472 registros):
  1. Detecta TODOS los placeholders antiguos (Acteck Aero One box, ADATA Legend 710,
     monitor Odyssey en laptops, motherboard en software, mini-PC con marca de agua PCEL),
     stubs 'noimage.jpg', clones multi-marca/cross-sell (<6KB de Intcomex) y VTC-3A..4B.
  2. Recupera fotografías reales oficiales verificadas por SKU / MPN desde:
       - CT Columna I ("Similar") + respaldo local en assets/img/catalog/**
       - Herencia MPN estricta intra-marca (verificada i=1)
       - CT Online Oficial (Algolia XMLHttpRequest por SKU/MPN + static.ctonline.mx CDN)
       - Intcomex México Oficial (solo <div class="mainImageDiv"> / <div id="swiper-thumbs">,
         excluyendo estrictamente carrusel cross-sell y noimage.jpg)
       - StarTech Official CDN (media.startech.com/cms/products/gallery_large/{mpn}.main.jpg)
       - Open Icecat API (live.icecat.biz/api/ con coincidencia exacta Marca + MPN)
  3. Descarta y reporta cualquier clon multi-marca detectado tras la descarga.
  4. Genera placeholders vectoriales minimalistas neutros VECTEC (cero cajas/marcas ajenas)
     para cualquier SKU sin foto oficial disponible (p.ej. licencias/pólizas ESD), y actualiza
     los archivos placeholders/*.jpg antes de regenerar catalogo_maestro_compact.json.
"""

from __future__ import annotations

import glob
import hashlib
import io
import json
import os
import re
import shutil
import sys
import threading
import time
import urllib.parse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Dict, List, Optional, Set, Tuple

import requests
from PIL import Image, ImageDraw, ImageFont

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from scripts.sincronizar_fuente_datos import clean_text, clean_sku, infer_brand, read_xlsx_workbook
from scripts.actualizar_catalogo_maestro import (
    PCC_DIR,
    PCC_DATA_DIR,
    PCC_IMG_DIR,
    PLACEHOLDER_DIR,
    CAT_PLACEHOLDER_MAP,
    CT_FETCH_HEADERS,
    parse_intcomex_all,
    compute_placeholder_md5s,
    _extract_brand_code,
)

COMPACT_JSON = os.path.join(PCC_DATA_DIR, "catalogo_maestro_compact.json")
REPORT_JSON = os.path.join(PCC_DATA_DIR, "reporte_recuperacion_imagenes.json")

ICECAT_BRAND_MAP: Dict[str, str] = {
    "STA": "StarTech.com",
    "HPE": "HPE",
    "HPI": "HP",
    "LEN": "Lenovo",
    "LEV": "Lenovo",
    "DEL": "Dell",
    "DDL": "Dell",
    "ASS": "ASUS",
    "ASU": "ASUS",
    "GIG": "Gigabyte",
    "MSI": "MSI",
    "KGN": "Kingston",
    "DAT": "ADATA",
    "LOG": "Logitech",
    "EPS": "Epson",
    "LXM": "Lexmark",
    "BRT": "Brother",
    "CNN": "Canon",
    "XRX": "Xerox",
    "TPL": "TP-Link",
    "TRL": "Tripp Lite",
    "APC": "APC",
    "LGE": "LG",
    "SMG": "Samsung",
    "BNQ": "BenQ",
    "AOC": "AOC",
    "VWS": "ViewSonic",
    "ACR": "Acer",
    "WD": "WD",
    "WDC": "WD",
    "SGT": "Seagate",
    "SAN": "SanDisk",
    "CRU": "Crucial",
    "CRS": "Corsair",
    "CLR": "Cooler Master",
    "PNY": "PNY",
    "DAH": "Dahua",
    "HIK": "Hikvision",
    "UBI": "Ubiquiti",
    "ZBR": "Zebra",
    "HNW": "Honeywell",
    "DTL": "Datalogic",
    "JBR": "Jabra",
    "PLY": "Poly",
    "PLT": "Poly",
    "MSF": "Microsoft",
    "INT": "Intel",
    "AMD": "AMD",
    "NXX": "Nexxt Solutions",
    "FOR": "Forza",
    "KLX": "Klip Xtreme",
    "XTK": "Xtech",
    "VGO": "Vorago",
    "RZR": "Razer",
    "JBL": "JBL",
}

GENERIC_TOKEN_STOP = {
    "DDR3", "DDR4", "DDR5", "HDMI", "USB2", "USB3", "SATA", "PCIE", "NVME", "WIFI",
    "WIFI6", "WIFI6E", "WIFI7", "CAT5", "CAT5E", "CAT6", "CAT6A", "GEN3", "GEN4",
    "GEN5", "GEN10", "GEN11", "100M", "305M", "120MM", "240MM", "360MM", "1080P",
    "1440P", "2160P", "400W", "500W", "550W", "600W", "650W", "700W", "750W", "850W",
    "1000W", "1200VA", "1500VA", "2000VA", "3000VA", "100HZ", "120HZ", "144HZ", "165HZ",
    "180HZ", "200HZ", "240HZ", "500GB", "240GB", "480GB", "512GB", "256GB", "128GB",
    "16GB", "32GB", "64GB", "8GB", "4GB", "1TB", "2TB", "4TB", "8TB", "10TB", "12TB",
    "16TB", "20TB", "LGA1700", "LGA1200", "LGA1851", "SOCKET", "MATX", "MITX", "ATX",
    "EIA-310", "ROHS", "NOM", "IEEE", "RJ45", "RJ-45", "USB-C", "USB-A", "TYPE-C",
    "BLUETOOTH", "WIRELESS", "1GBPS", "5GBPS", "10GBPS", "480MB", "5000MB", "VESA",
    "WIN11", "WINDOWS", "PROLIANT", "POWEREDGE", "THINKCENTRE", "THINKSTATION",
    "OPTIPLEX", "PROBOOK", "ELITEBOOK", "EXPERTBOOK", "IDEAPAD", "ULTRIUM", "LTO-7",
    "LTO-8", "LTO-9", "WORKFORCE", "ECOTANK", "LASERJET", "DESKJET", "DESIGNJET",
}

_TLS = threading.local()
_CT_ORIGIN_SEM = threading.Semaphore(4)


def _get_sessions() -> Tuple[requests.Session, requests.Session]:
    if not hasattr(_TLS, "ct_sess"):
        ct_s = requests.Session()
        ct_s.headers.update({
            "User-Agent": CT_FETCH_HEADERS["User-Agent"],
            "Accept": "application/json, text/javascript, */*; q=0.01",
            "Content-Type": "application/json",
            "Referer": "https://ctonline.mx/buscar/interactiva",
            "Origin": "https://ctonline.mx",
            "X-Requested-With": "XMLHttpRequest",
        })
        web_s = requests.Session()
        web_s.headers.update({
            "User-Agent": CT_FETCH_HEADERS["User-Agent"],
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8",
            "Accept-Language": "es-MX,es;q=0.9,en;q=0.8",
        })
        _TLS.ct_sess = ct_s
        _TLS.web_sess = web_s
    return _TLS.ct_sess, _TLS.web_sess


def extract_candidate_mpns(name: str, desc: str, raw_sku: str = "", explicit_mpn: str = "") -> List[str]:
    out: List[str] = []
    if explicit_mpn and len(explicit_mpn.strip()) >= 4:
        out.append(explicit_mpn.strip().upper())

    text = f"{name or ''} {desc or ''}".upper()
    raw_u = raw_sku.upper()

    # 1. Parenthesized or P/N labeled codes first (highest reliability in CT descriptions)
    for m in re.findall(r"\(([A-Z0-9][A-Z0-9./#-]{3,24})\)", text):
        if any(c.isdigit() for c in m) and any(c.isalpha() for c in m):
            out.append(m.split("#")[0].strip(" .,-"))
    for m in re.findall(r"(?:MODELO|P/N|N\.?\s*P\.?|PARTE)[:\s#]+([A-Z0-9][A-Z0-9./#-]{3,24})", text):
        if any(c.isdigit() for c in m):
            out.append(m.split("#")[0].strip(" .,-"))

    # 2. Alphanumeric model tokens with digits+letters
    for tok in re.findall(r"\b([A-Z0-9][A-Z0-9/-]{3,24})\b", text):
        if tok in GENERIC_TOKEN_STOP or tok == raw_u:
            continue
        if any(c.isdigit() for c in tok) and any(c.isalpha() for c in tok):
            if not re.match(r"^\d+(?:X\d+|HZ|MHZ|GHZ|W|VA|GB|TB|MB|MM|CM|M|FT|CM|V|A|MAH|AH|DPI|NIT|NITS|FPS|PPM|DPI)$", tok):
                out.append(tok)

    # Deduplicate preserving priority order
    seen: Set[str] = set()
    clean: List[str] = []
    for x in out:
        x = x.strip(" .,-;:/")
        if len(x) >= 4 and x not in GENERIC_TOKEN_STOP and x != raw_u and x not in seen:
            seen.add(x)
            clean.append(x)
    return clean[:6]


def encode_webp_bytes(img_bytes: bytes, quality: int = 85) -> Optional[Tuple[bytes, str, Tuple[int, int]]]:
    try:
        with Image.open(io.BytesIO(img_bytes)) as img:
            w, h = img.size
            if w < 100 or h < 100:
                return None
            if img.mode in ("RGBA", "LA", "P"):
                bg = Image.new("RGB", (w, h), (255, 255, 255))
                if img.mode == "P":
                    img = img.convert("RGBA")
                bands = img.split()
                if len(bands) >= 4:
                    bg.paste(img, mask=bands[3])
                else:
                    bg.paste(img)
                rgb = bg
            elif img.mode != "RGB":
                rgb = img.convert("RGB")
            else:
                rgb = img
            buf = io.BytesIO()
            rgb.save(buf, "WEBP", quality=quality)
            data = buf.getvalue()
            if len(data) < 900:
                return None
            return data, hashlib.md5(data).hexdigest(), (w, h)
    except Exception:
        return None


def compute_known_bad_md5s() -> Tuple[Set[str], Set[str]]:
    ph_md5s = compute_placeholder_md5s()
    extra_bad: Set[str] = set(ph_md5s)

    # Also compute placeholders at extra quality levels only if not in ph_md5s
    if os.path.isdir(PLACEHOLDER_DIR):
        for jpg in glob.glob(os.path.join(PLACEHOLDER_DIR, "*.jpg")):
            try:
                with Image.open(jpg) as im:
                    rgb = im.convert("RGB")
                    for q in (78, 88):
                        b = io.BytesIO()
                        rgb.save(b, "WEBP", quality=q)
                        extra_bad.add(hashlib.md5(b.getvalue()).hexdigest())
            except Exception:
                pass

    # Grab Intcomex official noimage.jpg hashes so we NEVER store it
    try:
        r = requests.get("https://store.intcomex.com/Content/Images/noimage.jpg", timeout=6)
        if r.status_code == 200 and len(r.content) > 200:
            for q in (80, 82, 85):
                res = encode_webp_bytes(r.content, quality=q)
                if res:
                    extra_bad.add(res[1])
    except Exception:
        pass

    return ph_md5s, extra_bad


def resolve_brand_for_icecat(item: Dict[str, Any], raw_sku: str, is_b: bool) -> List[str]:
    cands: List[str] = []
    m = str(item.get("m") or "").strip()
    if m and m.upper() != "VECTEC":
        cands.append(m)
    name_u = (item.get("n") or "").upper()
    b_code = _extract_brand_code(raw_sku)
    if b_code in ICECAT_BRAND_MAP:
        cands.append(ICECAT_BRAND_MAP[b_code])
    for tok, ic_brand in ICECAT_BRAND_MAP.items():
        if len(ic_brand) >= 3 and ic_brand.upper() in name_u:
            cands.append(ic_brand)
    if "HEWLETT" in name_u or "HPE " in name_u:
        cands.extend(["HPE", "HP"])
    if "STARTECH" in name_u:
        cands.insert(0, "StarTech.com")
    # Deduplicate
    seen = set()
    out = []
    for x in cands:
        xl = x.lower()
        if xl not in seen:
            seen.add(xl)
            out.append(x)
    return out[:4]


def fetch_and_validate(url: str, bad_md5s: Set[str], sess: requests.Session) -> Optional[Tuple[bytes, str]]:
    if not url or not url.startswith("http"):
        return None
    low = url.lower()
    if any(b in low for b in ("noimage", "sin_imagen", "no_image", "placeholder", "iconosofia", "/content/images/layout/")):
        return None
    try:
        # Encode spaces cleanly
        if " " in url:
            parsed = urllib.parse.urlsplit(url)
            url = urllib.parse.urlunsplit((
                parsed.scheme,
                parsed.netloc,
                urllib.parse.quote(urllib.parse.unquote(parsed.path), safe="/%"),
                parsed.query,
                parsed.fragment,
            ))
        r = sess.get(url, timeout=(2.5, 5))
        if r.status_code != 200 or len(r.content) < 1200:
            return None
        ct = r.headers.get("Content-Type", "").lower()
        if ct and "image" not in ct and "octet-stream" not in ct:
            return None
        enc = encode_webp_bytes(r.content, quality=85)
        if not enc:
            return None
        webp_bytes, h, _ = enc
        if h in bad_md5s:
            return None
        return webp_bytes, h
    except Exception:
        return None


def try_ct_sources(raw_sku: str, mpns: List[str], bad_md5s: Set[str]) -> Optional[Tuple[bytes, str, str]]:
    ct_sess, web_sess = _get_sessions()

    # 1. Fast CloudFront CDN static.ctonline.mx FIRST (zero WAF contention on origin PHP)
    for cu in (
        f"https://static.ctonline.mx/imagenes/{raw_sku}/{raw_sku}_full.jpg",
        f"https://static.ctonline.mx/imagenes/{raw_sku}/{raw_sku}_400.jpg",
        f"https://static.ctonline.mx/imagenes/{raw_sku}/{raw_sku}_1_400.jpg",
    ):
        got = fetch_and_validate(cu, bad_md5s, web_sess)
        if got:
            return got[0], got[1], "ct_static_cdn"

    # 2. CT Algolia search by SKU (rate-limited safely with Semaphore(4) + backoff on SSL/429)
    for attempt in range(3):
        try:
            with _CT_ORIGIN_SEM:
                ra = ct_sess.post("https://ctonline.mx/algolia_search/buscar", json={"b": raw_sku, "filtros": {}}, timeout=(3, 5))
                time.sleep(0.06)
            if ra.status_code == 200 and ra.text.strip().startswith("{"):
                hits = ((ra.json().get("datos") or {}).get("hits")) or []
                for hit in hits:
                    if str(hit.get("clave", "")).strip().upper() == raw_sku.upper():
                        iu = str(hit.get("imagen_url") or "").strip()
                        if iu:
                            cands = [iu.replace("_400.", "_full."), iu] if "_400." in iu else [iu]
                            for cu in cands:
                                got = fetch_and_validate(cu, bad_md5s, web_sess)
                                if got:
                                    return got[0], got[1], "ct_algolia_sku"
                        break
                break
            elif ra.status_code in (429, 502, 503):
                time.sleep(0.6 * (attempt + 1))
        except Exception:
            time.sleep(0.5 * (attempt + 1))

    # 3. CT Algolia search by MPN (strict exact numParte match)
    for mpn in mpns[:1]:
        if len(mpn) < 5:
            continue
        try:
            with _CT_ORIGIN_SEM:
                rb = ct_sess.post("https://ctonline.mx/algolia_search/buscar", json={"b": mpn, "filtros": {}}, timeout=(3, 5))
                time.sleep(0.06)
            if rb.status_code == 200 and rb.text.strip().startswith("{"):
                hits = ((rb.json().get("datos") or {}).get("hits")) or []
                mpn_c = re.sub(r"[^A-Z0-9]", "", mpn.upper())
                for hit in hits:
                    np_c = re.sub(r"[^A-Z0-9]", "", str(hit.get("numParte") or hit.get("modelo") or "").upper())
                    if np_c and np_c == mpn_c:
                        iu = str(hit.get("imagen_url") or "").strip()
                        if iu:
                            for cu in ([iu.replace("_400.", "_full."), iu] if "_400." in iu else [iu]):
                                got = fetch_and_validate(cu, bad_md5s, web_sess)
                                if got:
                                    return got[0], got[1], "ct_algolia_mpn"
                        break
        except Exception:
            pass

    return None


def _extract_intcomex_strict_imgs(html_text: str) -> List[str]:
    """Extrae URLs de imagen SOLO de la galería principal, jamás del carrusel cross-sell."""
    # Cut off everything starting from cross-sell carousel if present
    cut = re.split(r'js-crossSellProduct|cross-sell-margin', html_text, maxsplit=1, flags=re.I)[0]
    urls: List[str] = []

    # High-res rel= inside #swiper-thumbs first
    m_sw = re.search(r'<div[^>]*id=["\']swiper-thumbs["\'][^>]*>(.*?)</div>\s*</div>', cut, re.S | re.I)
    if m_sw:
        for rel in re.findall(r'rel=["\']([^"\']+\.(?:jpg|jpeg|png|webp))["\']', m_sw.group(1), re.I):
            urls.append(rel.strip())
        for src in re.findall(r'src=["\']([^"\']+\.(?:jpg|jpeg|png|webp))["\']', m_sw.group(1), re.I):
            urls.append(src.strip())

    # Main hero image container
    m_main = re.search(r'<div[^>]*class=["\'][^"\']*mainImageDiv[^"\']*["\'][^>]*>(.*?)</div>', cut, re.S | re.I)
    if m_main:
        for src in re.findall(r'<img[^>]+src=["\']([^"\']+)["\']', m_main.group(1), re.I):
            urls.append(src.strip())

    norm: List[str] = []
    seen: Set[str] = set()
    for u in urls:
        if u.startswith("//"):
            u = "https:" + u
        elif u.startswith("/"):
            u = "https://store.intcomex.com" + u
        if u.startswith("http") and u not in seen:
            seen.add(u)
            norm.append(u)
    return norm


def try_intcomex_source(bsku: str, mpns: List[str], bad_md5s: Set[str]) -> Optional[Tuple[bytes, str, str]]:
    _, web_sess = _get_sessions()
    cands_sku = [bsku]
    base_stripped = re.sub(r"-(?:B\d+|I)$", "", bsku, flags=re.I)
    if base_stripped and base_stripped not in cands_sku:
        cands_sku.append(base_stripped)

    for sk in cands_sku:
        try:
            r = web_sess.get(f"https://store.intcomex.com/es-XMX/Product/Detail/{urllib.parse.quote(sk)}", timeout=(5, 8))
            if r.status_code == 200 and "Product/Detail" in r.url:
                for img_u in _extract_intcomex_strict_imgs(r.text):
                    got = fetch_and_validate(img_u, bad_md5s, web_sess)
                    if got:
                        return got[0], got[1], "intcomex_main"
        except Exception:
            pass

    return None


def try_startech_and_icecat(
    item: Dict[str, Any],
    raw_sku: str,
    mpns: List[str],
    bad_md5s: Set[str],
) -> Optional[Tuple[bytes, str, str]]:
    _, web_sess = _get_sessions()
    is_b = str(item.get("s", "")).startswith("B-")
    is_startech = ("STA" == _extract_brand_code(raw_sku) or "STARTECH" in (item.get("n") or "").upper() or "STARTECH" in str(item.get("m") or "").upper())

    # 1. Direct StarTech high-res CDN
    if is_startech:
        for mpn in mpns:
            for m_var in (mpn.lower(), mpn.upper()):
                for su in (
                    f"https://media.startech.com/cms/products/gallery_large/{m_var}.main.jpg",
                    f"https://media.startech.com/cms/products/main/{m_var}.jpg",
                ):
                    got = fetch_and_validate(su, bad_md5s, web_sess)
                    if got:
                        return got[0], got[1], "startech_cdn"

    # 2. Open Icecat API (exact Brand + MPN match)
    brands = resolve_brand_for_icecat(item, raw_sku, is_b)
    if is_startech and "StarTech.com" not in brands:
        brands.insert(0, "StarTech.com")

    for br in brands[:1]:
        for mpn in mpns[:2]:
            if len(mpn) < 4:
                continue
            try:
                api_u = (
                    "https://live.icecat.biz/api/?UserName=openicecat-live&Language=es"
                    f"&Brand={urllib.parse.quote(br)}&ProductCode={urllib.parse.quote(mpn)}"
                )
                r = web_sess.get(api_u, timeout=(2.5, 4.5))
                if r.status_code == 200 and r.text.strip().startswith("{"):
                    data = r.json().get("data") or {}
                    img_obj = data.get("Image") or {}
                    for key in ("HighPic", "Pic500x500"):
                        iu = img_obj.get(key)
                        if iu:
                            got = fetch_and_validate(iu, bad_md5s, web_sess)
                            if got:
                                return got[0], got[1], f"icecat_{br}"
            except Exception:
                pass
    return None


def repair_single_item(task: Dict[str, Any], ctx: Dict[str, Any]) -> Dict[str, Any]:
    it = task["item"]
    full_sku = it["s"]
    is_b = full_sku.startswith("B-")
    raw_sku = full_sku[2:] if full_sku.startswith(("A-", "B-")) else full_sku
    fn = f"{full_sku}.webp" if is_b else f"{raw_sku}.webp"
    wp = os.path.join(PCC_IMG_DIR, fn)

    mpn_explicit = ctx["intc_mpns"].get(raw_sku, "") if is_b else ""
    mpns = extract_candidate_mpns(it.get("n", ""), it.get("d", ""), raw_sku, mpn_explicit)
    bad_md5s = ctx["bad_md5s"]

    # Pass A: StarTech-first for STA (avoids hammering CT origin for 391 StarTech SKUs)
    res = None
    is_sta = (_extract_brand_code(raw_sku) == "STA" or "STARTECH" in (it.get("n") or "").upper())
    if is_sta:
        res = try_startech_and_icecat(it, raw_sku, mpns, bad_md5s)
    if not res:
        if is_b:
            res = try_intcomex_source(raw_sku, mpns, bad_md5s)
            if not res:
                res = try_ct_sources(raw_sku, mpns, bad_md5s)
        else:
            res = try_ct_sources(raw_sku, mpns, bad_md5s)
            if not res:
                for mpn in mpns[:2]:
                    intc_hit = ctx["mpn_to_intc_sku"].get(mpn.upper())
                    if intc_hit:
                        res = try_intcomex_source(intc_hit, [mpn], bad_md5s)
                        if res:
                            res = (res[0], res[1], "ct_via_intcomex_mpn")
                            break

    # Pass B: Open Icecat API
    if not res and not is_sta:
        res = try_startech_and_icecat(it, raw_sku, mpns, bad_md5s)

    if res:
        webp_bytes, h, src_tag = res
        os.makedirs(os.path.dirname(wp), exist_ok=True)
        with open(wp, "wb") as f:
            f.write(webp_bytes)
        return {"sku": full_sku, "fn": fn, "status": "recovered", "source": src_tag, "md5": h}

    return {"sku": full_sku, "fn": fn, "status": "miss", "source": "none", "md5": None}


def generate_clean_vectec_placeholders() -> Dict[str, str]:
    """Reemplaza TODOS los placeholders engañosos (caja Acteck, SSD ADATA, etc.) por gráficos vectoriales neutros."""
    os.makedirs(PLACEHOLDER_DIR, exist_ok=True)

    # Label mapping per placeholder filename
    labels = {
        "acc_placeholder.jpg": ("ACCESORIOS Y PERIFERICOS", "ACC"),
        "aio_placeholder.jpg": ("ALL-IN-ONE", "AIO"),
        "cable_placeholder.jpg": ("CABLES Y ADAPTADORES", "CAB"),
        "cctv_placeholder.jpg": ("VIDEOVIGILANCIA Y CCTV", "CAM"),
        "clean_placeholder.jpg": ("LIMPIEZA Y MANTENIMIENTO", "MNT"),
        "cooling_placeholder.jpg": ("ENFRIAMIENTO", "FAN"),
        "cpu_placeholder.jpg": ("PROCESADORES", "CPU"),
        "elec_placeholder.jpg": ("AUDIO Y ELECTRONICA", "AUD"),
        "gab_placeholder.jpg": ("GABINETES", "GAB"),
        "gpu_placeholder.jpg": ("TARJETAS DE VIDEO", "GPU"),
        "imp_placeholder.jpg": ("IMPRESION Y ESCANEO", "IMP"),
        "keyboard_placeholder.jpg": ("TECLADOS Y PERIFERICOS", "KEY"),
        "lap_placeholder.jpg": ("LAPTOPS Y PORTATILES", "LAP"),
        "lb_placeholder.jpg": ("CLIMATIZACION", "CLM"),
        "mbd_placeholder.jpg": ("TARJETAS MADRE", "MBD"),
        "minipc_placeholder.jpg": ("MINI PCS Y NUCS", "NUC"),
        "mon_placeholder.jpg": ("MONITORES Y PANTALLAS", "MON"),
        "mouse_placeholder.jpg": ("RATONES Y MOUSES", "MOU"),
        "outlet_placeholder.jpg": ("OFERTAS Y LIQUIDACIONES", "OUT"),
        "pc_placeholder.jpg": ("EQUIPOS DE COMPUTO", "PC"),
        "pos_placeholder.jpg": ("PUNTO DE VENTA POS", "POS"),
        "psu_placeholder.jpg": ("FUENTES DE PODER", "PSU"),
        "ram_placeholder.jpg": ("MEMORIAS RAM", "RAM"),
        "redes_placeholder.jpg": ("REDES Y CONECTIVIDAD", "NET"),
        "sof_placeholder.jpg": ("SOFTWARE Y LICENCIAS", "LIC"),
        "ssd_placeholder.jpg": ("ALMACENAMIENTO SSD / HDD", "SSD"),
        "toner_placeholder.jpg": ("CONSUMIBLES Y TONERS", "INK"),
        "ups_placeholder.jpg": ("ENERGIA Y NO-BREAKS", "UPS"),
    }

    try:
        font_lg = ImageFont.truetype("C:/Windows/Fonts/arialbd.ttf", 44)
        font_md = ImageFont.truetype("C:/Windows/Fonts/arialbd.ttf", 34)
        font_sm = ImageFont.truetype("C:/Windows/Fonts/arial.ttf", 24)
        font_badge = ImageFont.truetype("C:/Windows/Fonts/consolab.ttf", 84)
    except Exception:
        font_lg = font_md = font_sm = font_badge = ImageFont.load_default()

    # Load VECTEC logo if exists to keep subtle watermark consistency
    new_hashes: Dict[str, str] = {}
    for jpg_fn, (label_txt, code_txt) in labels.items():
        img = Image.new("RGB", (1080, 1080), (10, 16, 30))
        draw = ImageDraw.Draw(img)

        # Subtle dark blueprint grid
        for x in range(0, 1080, 72):
            draw.line([(x, 0), (x, 1080)], fill=(18, 28, 50), width=1)
        for y in range(0, 1080, 72):
            draw.line([(0, y), (1080, y)], fill=(18, 28, 50), width=1)

        # Glowing frame border
        draw.rounded_rectangle([64, 64, 1016, 1016], radius=48, outline=(14, 116, 144), width=4, fill=(13, 21, 39))
        draw.rounded_rectangle([88, 88, 992, 992], radius=36, outline=(30, 58, 95), width=2)

        # Center hexagonal / rounded icon badge
        draw.rounded_rectangle([390, 290, 690, 590], radius=60, fill=(15, 32, 60), outline=(34, 211, 238), width=5)
        bbox = draw.textbbox((0, 0), code_txt, font=font_badge)
        tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
        draw.text((540 - tw / 2, 440 - th / 2 - 8), code_txt, fill=(103, 232, 249), font=font_badge)

        # Titles
        v_txt = "VECTEC · GUADALAJARA"
        vb = draw.textbbox((0, 0), v_txt, font=font_lg)
        draw.text((540 - (vb[2] - vb[0]) / 2, 650), v_txt, fill=(241, 245, 249), font=font_lg)

        lb = draw.textbbox((0, 0), label_txt, font=font_md)
        draw.text((540 - (lb[2] - lb[0]) / 2, 725), label_txt, fill=(34, 211, 238), font=font_md)

        sub1 = "VISTA REFERENCIAL DE CATEGORIA"
        sb1 = draw.textbbox((0, 0), sub1, font=font_sm)
        draw.text((540 - (sb1[2] - sb1[0]) / 2, 815), sub1, fill=(148, 163, 184), font=font_sm)

        sub2 = "Consulta especificaciones exactas por SKU en la ficha tecnica"
        sb2 = draw.textbbox((0, 0), sub2, font=font_sm)
        draw.text((540 - (sb2[2] - sb2[0]) / 2, 855), sub2, fill=(100, 116, 139), font=font_sm)

        out_jpg = os.path.join(PLACEHOLDER_DIR, jpg_fn)
        img.save(out_jpg, "JPEG", quality=88)

        # Precompute WebP hash too
        buf = io.BytesIO()
        img.save(buf, "WEBP", quality=82)
        new_hashes[jpg_fn] = hashlib.md5(buf.getvalue()).hexdigest()

    # Also save all category subpage fallback aliases expected by onerror handlers
    alias_map = {
        "almacenamiento-ssd_placeholder.jpg": "ssd_placeholder.jpg",
        "gabinetes_placeholder.jpg": "gab_placeholder.jpg",
        "impresoras_placeholder.jpg": "imp_placeholder.jpg",
        "laptops_placeholder.jpg": "lap_placeholder.jpg",
        "memorias-ram_placeholder.jpg": "ram_placeholder.jpg",
        "monitores_placeholder.jpg": "mon_placeholder.jpg",
        "procesadores_placeholder.jpg": "cpu_placeholder.jpg",
        "punto-de-venta_placeholder.jpg": "pos_placeholder.jpg",
        "tarjetas-de-video_placeholder.jpg": "gpu_placeholder.jpg",
        "tarjetas-madre_placeholder.jpg": "mbd_placeholder.jpg",
    }
    for alias_fn, src_fn in alias_map.items():
        shutil.copy2(os.path.join(PLACEHOLDER_DIR, src_fn), os.path.join(PLACEHOLDER_DIR, alias_fn))
    return new_hashes


def main() -> int:
    t0 = time.time()
    print("=" * 84, flush=True)
    print("  VECTEC - RECUPERACION MASIVA DE FOTOS REALES Y PURGA DE CAJAS/CLONES GENÉRICOS", flush=True)
    print("=" * 84, flush=True)

    with open(COMPACT_JSON, "r", encoding="utf-8-sig") as f:
        items: List[Dict[str, Any]] = json.load(f)

    # 1. Compute OLD placeholder + noimage + cross-brand clone hashes BEFORE replacing placeholders/ directory!
    old_ph_md5s, bad_md5s = compute_known_bad_md5s()

    # Scan all current WebPs on disk
    disk_md5: Dict[str, str] = {}
    disk_size: Dict[str, int] = {}
    md5_items: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for it in items:
        s = it["s"]
        is_b = s.startswith("B-")
        raw = s[2:] if s.startswith(("A-", "B-")) else s
        fn = f"{s}.webp" if is_b else f"{raw}.webp"
        wp = os.path.join(PCC_IMG_DIR, fn)
        if os.path.exists(wp):
            sz = os.path.getsize(wp)
            with open(wp, "rb") as fd:
                h = hashlib.md5(fd.read()).hexdigest()
            disk_md5[fn] = h
            disk_size[fn] = sz
            md5_items[h].append(it)

    # Detect corrupted i=1 clone hashes (cross-sell / multi-brand / tiny stubs)
    corrupted_i1_hashes: Set[str] = set()
    corrupted_skus: Set[str] = set()
    for h, grp in md5_items.items():
        if len(grp) < 2:
            continue
        sz = disk_size.get(
            (grp[0]["s"] if grp[0]["s"].startswith("B-") else grp[0]["s"][2:]) + ".webp",
            0,
        )
        # Distinct first words / brand markers
        brands = set((x.get("m") or "VECTEC").upper() for x in grp)
        b_codes = set(_extract_brand_code(x["s"][2:] if x["s"].startswith(("A-", "B-")) else x["s"]) for x in grp)
        # Legit shared images are ONLY within same vendor product (same brand + same model).
        # Flag any multi-brand Intcomex group, tiny <3.5KB clones, or cross-brand non-VECTEC collisions.
        non_vectec_brands = {b for b in brands if b and b != "VECTEC"}
        has_b_clones = all(x["s"].startswith("B-") for x in grp) and sz < 6500 and len(b_codes) >= 1 and len(non_vectec_brands) >= 2
        has_tiny_clones = sz < 3500 and len(grp) >= 3 and len(b_codes) >= 2
        has_multi_brand_non_vectec = len(non_vectec_brands) >= 2
        has_cross_prov_b_with_wrong_cats = (
            all(x["s"].startswith("B-") for x in grp)
            and len(non_vectec_brands) == 1
            and len(set(x.get("c") for x in grp)) >= 2
            and sz < 6000
        )
        if has_b_clones or has_tiny_clones or has_multi_brand_non_vectec or has_cross_prov_b_with_wrong_cats:
            corrupted_i1_hashes.add(h)
            for x in grp:
                corrupted_skus.add(x["s"])
        # Also specifically catch tiny stubs < 1200B in i=1 Intcomex regardless of group count
        if any(x["s"].startswith("B-") and x.get("i") == 1 for x in grp) and sz < 1200:
            corrupted_i1_hashes.add(h)
            for x in grp:
                corrupted_skus.add(x["s"])

    # Any single-item tiny stub < 1200B is also suspect
    for it in items:
        s = it["s"]
        is_b = s.startswith("B-")
        raw = s[2:] if s.startswith(("A-", "B-")) else s
        fn = f"{s}.webp" if is_b else f"{raw}.webp"
        if disk_size.get(fn, 99999) < 1200:
            corrupted_skus.add(s)

    bad_md5s.update(corrupted_i1_hashes)
    print(
        f"[Audit] Total={len(items):,} | OldPlaceholders/Bad={len(bad_md5s)} | Corrupted_i1_SKUs={len(corrupted_skus)}",
        flush=True,
    )

    # 2. First fix VTC-3A, VTC-3B, VTC-4A, VTC-4B using genuine Einarex P100 RGB ATX (GABEIN020)
    print("[Step 0] Fixing VTC-3A..4B with genuine Einarex P100 image...", flush=True)
    ein_res = try_ct_sources("GABEIN020", ["EXCS-PL-100R-B"], bad_md5s)
    if ein_res:
        ein_bytes, ein_h, ein_src = ein_res
        for tgt in ("GABEIN020.webp", "VTC-3A.webp", "VTC-3B.webp", "VTC-4A.webp", "VTC-4B.webp"):
            with open(os.path.join(PCC_IMG_DIR, tgt), "wb") as f:
                f.write(ein_bytes)
            disk_md5[tgt] = ein_h
            disk_size[tgt] = len(ein_bytes)
        print(f"  [OK] GABEIN020 + VTC-3A..4B updated from {ein_src} ({len(ein_bytes)} bytes)", flush=True)
    else:
        print("  [!] Failed to fetch GABEIN020", flush=True)

    # 3. Load Intcomex CSV MPNs & CT Excel Col I ("Similar") map for free instant recovery
    ct_candidates = [
        f for f in glob.glob(os.path.join(PCC_DATA_DIR, "*LISTA DE PRECIOS DE CT*.xlsx"))
        if not os.path.basename(f).startswith("~$")
    ]
    ct_excel = sorted(ct_candidates, key=os.path.getmtime, reverse=True)[0]
    wb_ct = read_xlsx_workbook(ct_excel)
    similar_map: Dict[str, str] = {}
    for sname, rows in wb_ct.items():
        if sname in ("LISTA DE PRECIOS", "INDICE", "DIRECTORIO", "DIRECTORIO DE COORDINADORES"):
            continue
        for _, cells in rows:
            f_val = clean_sku(cells.get("F") or "")
            i_val = clean_sku(cells.get("I") or "")
            if f_val and i_val and i_val != f_val and len(f_val) >= 5 and len(i_val) >= 5:
                similar_map[f_val] = i_val

    intc_raw = parse_intcomex_all(PCC_DATA_DIR)
    intc_list = list(intc_raw.values()) if isinstance(intc_raw, dict) else list(intc_raw)
    intc_mpns: Dict[str, str] = {}
    mpn_to_intc_sku: Dict[str, str] = {}
    for bdata in intc_list:
        bsku = clean_sku(bdata.get("sku") or bdata.get("s") or "")
        mpn = str(bdata.get("mpn") or bdata.get("part_number") or "").strip()
        if bsku and mpn:
            intc_mpns[bsku] = mpn
            mpn_to_intc_sku.setdefault(mpn.upper(), bsku)

    # Scan assets/img/catalog/** backups
    backup_imgs: Dict[str, str] = {}
    cat_root = os.path.join(PCC_IMG_DIR, "catalog")
    if os.path.isdir(cat_root):
        for root, _, files in os.walk(cat_root):
            for fn_b in files:
                if fn_b.lower().endswith((".jpg", ".jpeg", ".png", ".webp")):
                    stem = os.path.splitext(fn_b)[0].upper()
                    backup_imgs[stem] = os.path.join(root, fn_b)

    # Build repair list (all i==0 OR missing OR bad hash OR corrupted_skus)
    recent_cutoff = time.time() - 10800
    tasks: List[Dict[str, Any]] = []
    local_fixed = 0
    for it in items:
        s = it["s"]
        if s.startswith("VTC-") or s.startswith("A-CFG-"):
            continue
        is_b = s.startswith("B-")
        raw = s[2:] if s.startswith(("A-", "B-")) else s
        fn = f"{s}.webp" if is_b else f"{raw}.webp"
        wp = os.path.join(PCC_IMG_DIR, fn)
        h = disk_md5.get(fn)
        # Skip files already freshly recovered in the last 30 mins that pass bad_md5 check
        if h and h not in bad_md5s and disk_size.get(fn, 0) >= 1200 and os.path.exists(wp) and os.path.getmtime(wp) >= recent_cutoff:
            local_fixed += 1
            continue
        needs_fix = (
            it.get("i") == 0
            or not h
            or h in bad_md5s
            or s in corrupted_skus
        )
        if not needs_fix:
            continue

        # Local Pass 0a: assets/img/catalog/** backup
        recovered_locally = False
        if not is_b and raw.upper() in backup_imgs:
            try:
                enc = encode_webp_bytes(open(backup_imgs[raw.upper()], "rb").read(), quality=85)
                if enc and enc[1] not in bad_md5s:
                    with open(wp, "wb") as f:
                        f.write(enc[0])
                    disk_md5[fn] = enc[1]
                    local_fixed += 1
                    recovered_locally = True
            except Exception:
                pass

        # Local Pass 0b: CT Column I "Similar" genuine disk WebP
        if not recovered_locally and not is_b and raw in similar_map:
            sim_fn = f"{similar_map[raw]}.webp"
            sim_wp = os.path.join(PCC_IMG_DIR, sim_fn)
            sim_h = disk_md5.get(sim_fn)
            if sim_h and sim_h not in bad_md5s and os.path.exists(sim_wp):
                shutil.copy2(sim_wp, wp)
                disk_md5[fn] = sim_h
                local_fixed += 1
                recovered_locally = True

        if not recovered_locally:
            tasks.append({"item": it})

    print(f"[Pass Local] Recovered locally (catalog/** & CT Similar): {local_fixed} | Remote queue: {len(tasks)}", flush=True)

    # 4. Run concurrent remote recovery across CT Algolia, CT CDN, Intcomex mainImageDiv, StarTech CDN, Open Icecat
    ctx = {
        "bad_md5s": bad_md5s,
        "intc_mpns": intc_mpns,
        "mpn_to_intc_sku": mpn_to_intc_sku,
    }
    stats = Counter()
    results: List[Dict[str, Any]] = []
    if tasks:
        with ThreadPoolExecutor(max_workers=10) as ex:
            futs = [ex.submit(repair_single_item, t, ctx) for t in tasks]
            for idx, fut in enumerate(as_completed(futs), 1):
                r = fut.result()
                results.append(r)
                stats[r["status"]] += 1
                if r["status"] == "recovered":
                    stats[f"src:{r['source']}"] += 1
                    disk_md5[r["fn"]] = r["md5"]
                if idx % 100 == 0 or idx == len(tasks):
                    print(
                        f"  -> Progreso {idx}/{len(tasks)}: recuperadas={stats['recovered']} | sin_foto={stats['miss']} "
                        f"({dict((k, v) for k, v in stats.items() if k.startswith('src:'))})",
                        flush=True,
                    )

    # 5. Post-download duplicate / cross-brand clone check across newly fetched WebPs
    new_md5_groups: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for it in items:
        s = it["s"]
        is_b = s.startswith("B-")
        raw = s[2:] if s.startswith(("A-", "B-")) else s
        fn = f"{s}.webp" if is_b else f"{raw}.webp"
        wp = os.path.join(PCC_IMG_DIR, fn)
        if os.path.exists(wp):
            h = hashlib.md5(open(wp, "rb").read()).hexdigest()
            new_md5_groups[h].append(it)

    post_bad_md5s = set(bad_md5s)
    clones_removed = 0
    for h, grp in new_md5_groups.items():
        if len(grp) >= 4:
            b_codes = set(_extract_brand_code(x["s"][2:] if x["s"].startswith(("A-", "B-")) else x["s"]) for x in grp)
            if len(b_codes) >= 3:
                post_bad_md5s.add(h)

    # 6. Replace ALL deceptive placeholder JPGs with clean brand-free dark VECTEC category vectors,
    #    and overwrite EVERY remaining genuine i=0 / bad_md5 file on disk so NO Acteck mouse box or ADATA SSD ever remains!
    print("\n[Pass Clean Placeholders] Generating neutral dark-tech VECTEC category cards...", flush=True)
    generate_clean_vectec_placeholders()
    # Copy clean acc_placeholder as fallback if needed and map per cat
    rendered_clean = 0
    for it in items:
        s = it["s"]
        if s.startswith("VTC-") or s.startswith("A-CFG-"):
            continue
        is_b = s.startswith("B-")
        raw = s[2:] if s.startswith(("A-", "B-")) else s
        fn = f"{s}.webp" if is_b else f"{raw}.webp"
        wp = os.path.join(PCC_IMG_DIR, fn)
        h = hashlib.md5(open(wp, "rb").read()).hexdigest() if os.path.exists(wp) else ""
        if not h or h in post_bad_md5s:
            jpg_name = CAT_PLACEHOLDER_MAP.get(it.get("c", "accesorios_perifericos"), "acc_placeholder.jpg")
            src_jpg = os.path.join(PLACEHOLDER_DIR, jpg_name)
            if not os.path.exists(src_jpg):
                src_jpg = os.path.join(PLACEHOLDER_DIR, "acc_placeholder.jpg")
            with Image.open(src_jpg) as im:
                im.convert("RGB").save(wp, "WEBP", quality=82)
            rendered_clean += 1
            if h in post_bad_md5s:
                clones_removed += 1

    # Also regenerate VTC-1A..4B clean copy (and A-CFG-* if using VTC photos)
    report = {
        "duration_sec": round(time.time() - t0, 1),
        "queue_total": len(tasks),
        "local_fixed": local_fixed,
        "remote_stats": dict(stats),
        "clean_placeholders_rendered": rendered_clean,
        "bad_or_clone_files_purged": clones_removed,
        "misses_sample": [r["sku"] for r in results if r["status"] == "miss"][:50],
    }
    with open(REPORT_JSON, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2, ensure_ascii=False)

    print("\n" + "=" * 84, flush=True)
    print(f"  FINALIZADO en {report['duration_sec']}s", flush=True)
    print(f"  Locales recuperadas: {local_fixed} | Remotas recuperadas: {stats['recovered']} | Sin foto oficial: {stats['miss']}", flush=True)
    print(f"  Placeholders antiguos/clones purgados: {clones_removed} | Limpios renderizados: {rendered_clean}", flush=True)
    print("=" * 84, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
