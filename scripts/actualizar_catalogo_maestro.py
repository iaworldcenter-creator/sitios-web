#!/usr/bin/env python3
"""
VECTEC - Pipeline Maestro Unificado de Catalogo y Cuarentena (Semana 1322+)
Reusable: detecta automaticamente el archivo CT LISTA DE PRECIOS y CONFIGURACIONES
mas reciente en pc-custom-lab/data/, ingesta Intcomex CSV (UTF-16LE), aplica
reglas semanticas + overrides JEV con guardrails, limpia titulos sin cortes a
mitad de palabra, envia outliers y bajas a cuarentena bidireccional sin eliminar
ningun articulo ni imagen, audita hashes reales de imagenes (i=1 vs i=0) con
herencia MPN y placeholders WebP, y regenera buscador, ensambles, liquidaciones,
vitrinas (67 departamentos exactos) y escaparates de las 6 boutiques.
"""

from __future__ import annotations

import csv
import glob
import hashlib
import io
import json
import os
import re
import shutil
import sys
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Any, Dict, List, Optional, Set, Tuple

import openpyxl
import requests
from PIL import Image

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS_DIR = os.path.join(BASE_DIR, "scripts")
PCC_DIR = os.path.join(BASE_DIR, "pc-custom-lab")
PCC_DATA_DIR = os.path.join(PCC_DIR, "data")
ROOT_DATA_DIR = os.path.join(BASE_DIR, "data")
PCC_IMG_DIR = os.path.join(PCC_DIR, "assets", "img")
PLACEHOLDER_DIR = os.path.join(PCC_IMG_DIR, "placeholders")

for p in (BASE_DIR, SCRIPTS_DIR):
    if p not in sys.path:
        sys.path.insert(0, p)

from scripts.sincronizar_fuente_datos import (
    FACTOR_LISTA,
    MARGEN_OFERTA,
    TIPO_CAMBIO,
    _find_latest_ct_file,
    clean_sku,
    clean_text,
)
from scripts.clasificador_semantico_vectec import (
    DEPARTAMENTOS_OFICIALES as DEPARTAMENTOS,
    DEPT_ID_SET,
    clasificar_producto_semantico,
)

LEYENDA_LEGAL = (
    "Precio en pesos mexicanos (MXN). "
    "Precio sujeto a cambio o variación sin previo aviso debido a la fluctuación cambiaria del dólar."
)

# Sin bloqueos artificiales sobre precios reales del Excel distribuidor
QUARANTINE_ANOMALY_SKUS: Set[str] = set()

CONSUMER_CAPPED_DEPTS: Set[str] = {
    "diademas_headsets",
    "ratones_mouse",
    "teclados",
    "combos_teclado_mouse",
    "memorias_usb_pendrives",
    "tarjetas_microsd",
    "limpieza_mantenimiento",
    "candados_seguridad_laptop",
    "mochilas_fundas_maletines",
}

CAT_PLACEHOLDER_MAP: Dict[str, str] = {
    "procesadores": "cpu_placeholder.jpg",
    "tarjetas_madre": "mbd_placeholder.jpg",
    "memorias_ram_pc": "ram_placeholder.jpg",
    "memorias_ram_laptop": "ram_placeholder.jpg",
    "memorias_ram_servidor": "ram_placeholder.jpg",
    "memorias_usb_pendrives": "ssd_placeholder.jpg",
    "tarjetas_microsd": "ssd_placeholder.jpg",
    "ssds_m2_nvme": "ssd_placeholder.jpg",
    "discos_duros_hdd_internos": "ssd_placeholder.jpg",
    "discos_duros_externos": "ssd_placeholder.jpg",
    "gabinetes": "gab_placeholder.jpg",
    "tarjetas_video": "gpu_placeholder.jpg",
    "enfriamiento": "cooling_placeholder.jpg",
    "fuentes_energia": "psu_placeholder.jpg",
    "monitores_pantallas": "mon_placeholder.jpg",
    "teclados": "keyboard_placeholder.jpg",
    "ratones_mouse": "mouse_placeholder.jpg",
    "combos_teclado_mouse": "keyboard_placeholder.jpg",
    "laptops_portatiles": "lap_placeholder.jpg",
    "mini_pcs_nuc": "minipc_placeholder.jpg",
    "computadoras_ensambladas": "pc_placeholder.jpg",
    "computadoras_all_in_one": "aio_placeholder.jpg",
    "servidores_enterprise": "gab_placeholder.jpg",
    "no_breaks_ups": "ups_placeholder.jpg",
    "reguladores_voltaje": "ups_placeholder.jpg",
    "cargadores_baterias_powerbanks": "elec_placeholder.jpg",
    "camaras_seguridad_cctv": "cctv_placeholder.jpg",
    "grabadores_dvr_nvr": "cctv_placeholder.jpg",
    "control_acceso_biometricos": "cctv_placeholder.jpg",
    "alarmas_sensores_seguridad": "cctv_placeholder.jpg",
    "switches_red": "redes_placeholder.jpg",
    "routers_access_points": "redes_placeholder.jpg",
    "antenas_radioenlaces": "redes_placeholder.jpg",
    "cableado_estructurado": "cable_placeholder.jpg",
    "fibra_optica_transceivers": "cable_placeholder.jpg",
    "cables_adaptadores": "cable_placeholder.jpg",
    "impresoras_multifuncionales": "imp_placeholder.jpg",
    "plotters_gran_formato": "imp_placeholder.jpg",
    "escaneres_digitalizadores": "imp_placeholder.jpg",
    "toners_laser": "toner_placeholder.jpg",
    "tintas_cartuchos": "toner_placeholder.jpg",
    "etiquetas_ribbons": "toner_placeholder.jpg",
    "punto_de_venta": "pos_placeholder.jpg",
    "sistemas_operativos": "sof_placeholder.jpg",
    "ofimatica_productividad": "sof_placeholder.jpg",
    "software_contable_administrativo": "sof_placeholder.jpg",
    "antivirus_seguridad_digital": "sof_placeholder.jpg",
    "garantias_polizas_servicio": "sof_placeholder.jpg",
    "limpieza_mantenimiento": "clean_placeholder.jpg",
}

CFG_SPEC_TABLE: List[Tuple[str, int, str, str, str, str]] = [
    # (sheet, row_idx, col, sku, title, brand)
    ("INTEL 14va GEN", 15, "D", "A-CFG-INTEL-14400", 'PC VECTEC Elite Intel Core i5-14400 | ASUS B760M | 16GB RAM | 1TB HDD | Kit Naceb 4en1 + Monitor 19.5"', "INTEL / ASUS"),
    ("INTEL 14va GEN", 15, "E", "A-CFG-INTEL-14700", 'PC VECTEC Pro Intel Core i7-14700 | ASUS B760M | 16GB RAM | 1TB HDD | Kit Naceb 4en1 + Monitor 19.5"', "INTEL / ASUS"),
    ("INTEL 14va GEN", 15, "F", "A-CFG-INTEL-14900", 'PC VECTEC Master Intel Core i9-14900 | ASUS B760M | 16GB RAM | 1TB HDD | Kit Naceb 4en1 + Monitor 19.5"', "INTEL / ASUS"),
    ("INTEL 12va GEN", 15, "D", "A-CFG-INTEL-12400", 'PC VECTEC Entry Intel Core i5-12400 | ASUS H610M | 8GB RAM | 1TB HDD | Kit Naceb 4en1 + Monitor 19.5"', "INTEL / ASUS"),
    ("INTEL 12va GEN", 15, "E", "A-CFG-INTEL-12700", 'PC VECTEC Plus Intel Core i7-12700 | ASUS H610M | 8GB RAM | 1TB HDD | Kit Naceb 4en1 + Monitor 19.5"', "INTEL / ASUS"),
    ("INTEL 12va GEN", 15, "F", "A-CFG-INTEL-12900", 'PC VECTEC Power Intel Core i9-12900 | ASUS H610M | 8GB RAM | 1TB HDD | Kit Naceb 4en1 + Monitor 19.5"', "INTEL / ASUS"),
    ("AMD RYZEN", 16, "D", "A-CFG-RYZEN-5600X", 'PC VECTEC Gamer Speed AMD Ryzen 5 5600X | ROG Strix B550 WiFi | 8GB RAM | 1TB | GT730 + Monitor 19.5"', "AMD / ASUS ROG"),
    ("AMD RYZEN", 16, "E", "A-CFG-RYZEN-5700X", 'PC VECTEC Gamer Pro AMD Ryzen 7 5700X | ROG Strix B550 WiFi | 8GB RAM | 1TB | GT730 + Monitor 19.5"', "AMD / ASUS ROG"),
    ("AMD RYZEN", 16, "F", "A-CFG-RYZEN-5900XT", 'PC VECTEC Gamer Master AMD Ryzen 9 5900XT | ROG Strix B550 WiFi | 8GB RAM | 1TB | GT730 + Monitor 19.5"', "AMD / ASUS ROG"),
    ("AMD RYZEN G", 15, "D", "A-CFG-APU-5700G", 'PC VECTEC Workstation APU AMD Ryzen 7 5700G Radeon Vega 8 | ASUS B550M AC | 16GB RAM | 1TB + Monitor 19.5"', "AMD / ASUS"),
    ("AMD RYZEN G", 15, "E", "A-CFG-APU-5600GT", 'PC VECTEC APU eSports AMD Ryzen 5 5600GT Radeon Vega 7 | ASUS B550M AC | 16GB RAM | 1TB + Monitor 19.5"', "AMD / ASUS"),
    ("AMD RYZEN G", 15, "F", "A-CFG-APU-5300G", 'PC VECTEC Office APU AMD Ryzen 3 5300G Radeon Vega 6 | ASUS B550M AC | 16GB RAM | 1TB + Monitor 19.5"', "AMD / ASUS"),
]

BOUTIQUE_STORES: Dict[str, List[str]] = {
    "bazar-viamx-nfl.gdl": [
        "no_breaks_ups", "cableado_estructurado", "switches_red", "camaras_seguridad_cctv", "grabadores_dvr_nvr", "routers_access_points"
    ],
    "cigarros-bazar": [
        "discos_duros_externos", "procesadores", "tarjetas_madre", "enfriamiento", "ssds_m2_nvme"
    ],
    "dulces-bazar": [
        "ssds_m2_nvme", "discos_duros_hdd_internos", "memorias_ram_pc", "procesadores", "monitores_pantallas", "accesorios_perifericos"
    ],
    "kiosco-digital": [
        "monitores_pantallas", "impresoras_multifuncionales", "punto_de_venta", "antivirus_seguridad_digital", "software_contable_administrativo"
    ],
    "mi-puesto-bazar": [
        "memorias_usb_pendrives", "cargadores_baterias_powerbanks", "bocinas_sonido", "diademas_headsets", "cables_adaptadores"
    ],
    "ofertas-y-liquidaciones": [
        "memorias_ram_pc", "ssds_m2_nvme", "memorias_ram_laptop", "memorias_ram_servidor", "memorias_usb_pendrives"
    ],
}


def detect_week_tag(excel_path: str) -> str:
    m = re.search(r"(\d{4})\s+LISTA DE PRECIOS", os.path.basename(excel_path), re.IGNORECASE)
    return m.group(1) if m else "latest"


def clean_word_title(text: str, max_len: int = 128) -> str:
    """Extrae título limpio sin cortar palabras a la mitad ni dejar signos huérfanos."""
    t = clean_text(text or "")
    t = re.sub(r",,+", ",", t)
    t = re.sub(r"\s+([,.;:])", r"\1", t)
    t = re.sub(r"\s{2,}", " ", t).strip(" ,;-/")
    if not t:
        return "Producto VECTEC"
    if len(t) <= max_len:
        return t
    sub = t[: max_len + 1]
    # Prefiere cortar en puntuación limpia después de 55 caracteres
    for sep in (". ", "; ", ", "):
        idx = sub.rfind(sep, 52, max_len + 1)
        if idx > 0:
            cand = sub[:idx].strip(" ,;-/")
            if len(cand) >= 40:
                return cand
    # Corta al último espacio completo sin truncar palabras
    sp = sub.rfind(" ", 0, max_len + 1)
    if sp > 25:
        cand = sub[:sp].strip(" ,;-/(:")
        if cand:
            return cand
    return t[:max_len].strip(" ,;-/")


def build_full_description(raw_desc: str, fallback_title: str) -> str:
    d = clean_text(raw_desc or "")
    d = re.sub(r",,+", ",", d)
    d = re.sub(r"\s{2,}", " ", d).strip()
    if not d:
        d = fallback_title
    # Evita duplicar la leyenda si ya venia adherida
    d = re.sub(
        r"\s*Precio en pesos mexicanos \(MXN\)\..*$",
        "",
        d,
        flags=re.IGNORECASE,
    ).strip()
    return f"{d} {LEYENDA_LEGAL}".strip()


def _extract_brand_code(sku_stem: str) -> str:
    s = sku_stem.upper()
    if s.startswith("B-"):
        core = re.sub(r"-B\d+$", "", s[2:])
        m = re.search(r"([A-Z]{3})\d*$", core)
        return m.group(1) if m else core[:3]
    # CT: XXXBBB999 -> BBB es marca
    return s[3:6] if len(s) >= 6 else s[:3]


def _extract_mpns(text: str) -> List[str]:
    found: List[str] = []
    for tok in re.findall(r"\b([A-Z0-9]{2,}[/-][A-Z0-9/-]{2,})\b", text.upper()):
        if len(tok) >= 6 and any(c.isdigit() for c in tok) and any(c.isalpha() for c in tok):
            if not re.match(r"^\d+X\d+", tok) and not tok.endswith(("GHZ", "MHZ", "MBPS", "GBPS", "MM", "CM")):
                found.append(tok)
    for m in re.findall(r"(?:MODELO|N\.?\s*P\.?|PARTE)[:\s]+([A-Z0-9][A-Z0-9-]{4,})\b", text.upper()):
        if any(c.isdigit() for c in m):
            found.append(m)
    return list(dict.fromkeys(found))


def compute_placeholder_md5s() -> Set[str]:
    hashes: Set[str] = set()
    if not os.path.isdir(PLACEHOLDER_DIR):
        return hashes
    for jpg in glob.glob(os.path.join(PLACEHOLDER_DIR, "*.jpg")):
        try:
            with Image.open(jpg) as im:
                rgb = im.convert("RGB")
                for q in (75, 80, 82, 85, 90):
                    buf = io.BytesIO()
                    rgb.save(buf, "WEBP", quality=q)
                    hashes.add(hashlib.md5(buf.getvalue()).hexdigest())
        except Exception:
            pass
    return hashes


def scan_disk_images() -> Tuple[Dict[str, str], Set[str]]:
    """Escanea todos los WebP en disco y detecta clones multi-marca falsos + placeholders."""
    ph_md5s = compute_placeholder_md5s()
    file_md5: Dict[str, str] = {}
    md5_files: Dict[str, List[str]] = defaultdict(list)
    tiny_files: Set[str] = set()

    if not os.path.isdir(PCC_IMG_DIR):
        return file_md5, set()

    for wp in glob.glob(os.path.join(PCC_IMG_DIR, "*.webp")):
        fn = os.path.basename(wp)
        sz = os.path.getsize(wp)
        if sz <= 500:
            tiny_files.add(fn)
            continue
        with open(wp, "rb") as f:
            h = hashlib.md5(f.read()).hexdigest()
        file_md5[fn] = h
        md5_files[h].append(fn)

    bad_md5s: Set[str] = set(ph_md5s)
    for h, fns in md5_files.items():
        if len(fns) >= 6:
            brands = {_extract_brand_code(os.path.splitext(fn)[0]) for fn in fns}
            if len(brands) >= 3:
                bad_md5s.add(h)
    return file_md5, bad_md5s


CT_FETCH_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/html, application/xhtml+xml, image/webp, */*",
    "Accept-Language": "es-MX,es;q=0.9,en;q=0.8",
    "Referer": "https://ctonline.mx/buscar/interactiva",
    "Origin": "https://ctonline.mx",
}


def _save_bytes_as_webp(img_bytes: bytes, dest_path: str) -> bool:
    try:
        with Image.open(io.BytesIO(img_bytes)) as img:
            if img.width < 50 or img.height < 50:
                return False
            if img.mode in ("RGBA", "LA", "P"):
                bg = Image.new("RGB", img.size, (255, 255, 255))
                if img.mode == "P":
                    img = img.convert("RGBA")
                bands = img.split()
                bg.paste(img, mask=bands[3]) if len(bands) >= 4 else bg.paste(img)
                img = bg
            elif img.mode != "RGB":
                img = img.convert("RGB")
            os.makedirs(os.path.dirname(dest_path), exist_ok=True)
            img.save(dest_path, "WEBP", quality=85)
            return True
    except Exception:
        return False


def _download_single_ct_image(row: Dict[str, Any]) -> Tuple[str, str]:
    raw_sku = row["sku"]
    dest_path = os.path.join(PCC_IMG_DIR, f"{raw_sku}.webp")
    sess = requests.Session()
    sess.headers.update(CT_FETCH_HEADERS)

    # 1. Consulta publica CT Online (Algolia search exact clave -> imagen_url)
    try:
        ra = sess.post("https://ctonline.mx/algolia_search/buscar", json={"b": raw_sku, "filtros": {}}, timeout=(3, 6))
        if ra.status_code == 200:
            hits = ((ra.json().get("datos") or {}).get("hits")) or []
            for hit in hits:
                if str(hit.get("clave", "")).strip().upper() == raw_sku.upper():
                    iu = str(hit.get("imagen_url") or "").strip()
                    if iu and not any(b in iu.lower() for b in ("sin_imagen", "no_image", "placeholder")):
                        for cand in ([iu.replace("_400.", "_full."), iu] if "_400." in iu else [iu]):
                            ri = sess.get(cand, timeout=(3, 5))
                            if ri.status_code == 200 and len(ri.content) > 1500 and "image" in ri.headers.get("Content-Type", "image"):
                                if _save_bytes_as_webp(ri.content, dest_path):
                                    return raw_sku, "algolia"
                    break
    except Exception:
        pass

    # 2. Patron directo static.ctonline.mx
    for url in (
        f"https://static.ctonline.mx/imagenes/{raw_sku}/{raw_sku}_full.jpg",
        f"https://static.ctonline.mx/imagenes/{raw_sku}/{raw_sku}_400.jpg",
        f"https://static.ctonline.mx/imagenes/{raw_sku}/{raw_sku}_1_full.jpg",
    ):
        try:
            r = sess.get(url, timeout=(2.5, 4.5))
            if r.status_code == 200 and len(r.content) > 1500 and "image" in r.headers.get("Content-Type", "image"):
                if _save_bytes_as_webp(r.content, dest_path):
                    return raw_sku, "cdn"
        except Exception:
            pass

    # 3. Redireccion de ficha Columna L
    ficha = row.get("ficha_url") or f"https://ctonline.mx/buscar/productos?b={raw_sku}"
    try:
        r = sess.get(ficha, timeout=(3.5, 6), allow_redirects=True)
        if r.status_code == 200 and "buscar/interactiva" not in r.url:
            imgs = re.findall(
                r"https://static\.ctonline\.mx/(?:imagenes|img/productos)/[^\s\"'<>]+\.(?:jpg|jpeg|png|webp)",
                r.text,
                re.I,
            )
            imgs_sorted = sorted(
                set(imgs),
                key=lambda u: (0 if "_full" in u else (1 if "_400" in u else 2), len(u)),
            )
            for img_u in imgs_sorted:
                if "_100" in img_u or "_50" in img_u:
                    continue
                try:
                    ri = sess.get(img_u, timeout=(3, 5))
                    if ri.status_code == 200 and len(ri.content) > 1500 and _save_bytes_as_webp(ri.content, dest_path):
                        return raw_sku, "col_l"
                except Exception:
                    pass
    except Exception:
        pass
    return raw_sku, "miss"


def render_placeholder_webp(cat: str, dest_path: str) -> bool:
    jpg_name = CAT_PLACEHOLDER_MAP.get(cat, "acc_placeholder.jpg")
    src = os.path.join(PLACEHOLDER_DIR, jpg_name)
    if not os.path.exists(src):
        src = os.path.join(PLACEHOLDER_DIR, "acc_placeholder.jpg")
    if not os.path.exists(src):
        return False
    os.makedirs(os.path.dirname(dest_path), exist_ok=True)
    with Image.open(src) as im:
        im.convert("RGB").save(dest_path, "WEBP", quality=82)
    return True


def check_ct_price_anomaly(
    full_sku: str,
    cat: str,
    h_flag: str,
    raw_p: float,
    p_calc: float,
    old_p: float,
) -> Optional[str]:
    """Respeta estrictamente el precio del Excel CT salvo costos <= 0."""
    if full_sku in QUARANTINE_ANOMALY_SKUS:
        return "explicit_anomaly_quarantine"
    if p_calc <= 0 or raw_p <= 0:
        return "zero_or_negative_price"
    return None


def recalculate_vectec_8_builds(
    ct_raw: List[Dict[str, Any]],
    old_by_sku: Dict[str, Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Recalcula las 8 PCs VECTEC desde sus componentes reales de Excel x 2.20."""
    spec_path = os.path.join(PCC_DATA_DIR, "vectec_builds_spec.json")
    if not os.path.exists(spec_path):
        return [it for it in old_by_sku.values() if it.get("prov") == "VECTEC"]

    with open(spec_path, "r", encoding="utf-8-sig") as f:
        specs = json.load(f)

    ct_by_sku = {r["sku"]: r for r in ct_raw}
    out_items: List[Dict[str, Any]] = []

    for b in specs:
        vtc_sku = b["sku_ensamble"]
        total_cost = 0.0
        total_pub = 0.0
        comp_lines: List[str] = []
        for c in b.get("componentes", []):
            c_sku = c["sku"]
            cant = int(c.get("cant", 1) or 1)
            if c_sku == "INCLUIDO_BOX":
                c["costo_unit"] = 0.0
                c["pub_unit"] = 0.0
                c["sub_costo"] = 0.0
                c["sub_pub"] = 0.0
                continue
            src = ct_by_sku.get(c_sku)
            if src:
                c["costo_unit"] = round(float(src["costo_mxn"]), 2)
                c["stock"] = 15
            else:
                c["stock"] = 0
            c["pub_unit"] = round(float(c["costo_unit"]) * MARGEN_OFERTA, 2)
            c["sub_costo"] = round(float(c["costo_unit"]) * cant, 2)
            c["sub_pub"] = round(float(c["pub_unit"]) * cant, 2)
            total_cost += c["sub_costo"]
            total_pub += c["sub_pub"]
            if c.get("cat") != "Disipador CPU" or "Líquido" in c.get("desc_resumen", "") or "Doble" in c.get("desc_resumen", ""):
                comp_lines.append(f"{c['cat']}: {c['desc_resumen']}")

        total_cost = round(total_cost, 2)
        total_pub = round(total_pub, 2)
        b["suma_costo_lista"] = total_cost
        b["precio_publico_total"] = total_pub
        b["margen_bruto"] = round(total_pub - total_cost, 2)

        prev = old_by_sku.get(vtc_sku, {})
        specs_str = " | ".join(comp_lines)
        desc_completa = (
            f"{b['nombre']}. Marca oficial Vectec (Vector Tecnológico). {b['target_user']}. "
            f"Especificaciones clave: {specs_str}. "
            f"Ensamble profesional certificado en México con pruebas de estrés térmico de 24 horas, "
            f"gestión de cableado de grado limpio, actualización de BIOS y garantía oficial Vectec. "
            f"Precio en pesos mexicanos (MXN) con IVA incluido."
        )
        out_items.append({
            "s": vtc_sku,
            "prov": "VECTEC",
            "prov_nom": "Vectec",
            "n": b["nombre"],
            "c": "computadoras_ensambladas",
            "m": "VECTEC",
            "p": total_pub,
            "u": round(total_cost / TIPO_CAMBIO, 2),
            "o": total_pub,
            "y": total_pub,
            "d": desc_completa,
            "stk": 15,
            "est_com": "disponible",
            "ficha_url": "",
            "a": 0,
            "i": 1,
            "subgrupo_label": "Computadoras Ensambladas Vectec",
            "k": prev.get("k") or [f"assets/img/{vtc_sku}.webp"],
        })

    with open(spec_path, "w", encoding="utf-8") as f:
        json.dump(specs, f, indent=2, ensure_ascii=False)
    return out_items


def parse_ct_excel_with_hyperlinks(excel_path: str) -> List[Dict[str, Any]]:
    wb = openpyxl.load_workbook(excel_path, data_only=True)
    items: List[Dict[str, Any]] = []
    seen: Set[str] = set()
    skip_sheets = {"LISTA DE PRECIOS", "INDICE", "DIRECTORIO", "DIRECTORIO DE COORDINADORES"}
    for sname in wb.sheetnames:
        if sname in skip_sheets:
            continue
        ws = wb[sname]
        pcol = "J"
        subg = sname
        for row in ws.iter_rows(min_row=1):
            cells = {c.column_letter: c for c in row if c.value is not None or c.hyperlink is not None}
            f_cell = cells.get("F")
            f_val = str(f_cell.value).strip() if f_cell and f_cell.value is not None else ""
            g_cell = cells.get("G")
            g_val = clean_text(str(g_cell.value)) if g_cell and g_cell.value is not None else ""

            if f_val.upper() == "CLAVE" and g_val:
                subg = g_val
                i_txt = str(cells.get("I").value).strip().upper() if cells.get("I") and cells.get("I").value is not None else ""
                j_txt = str(cells.get("J").value).strip().upper() if cells.get("J") and cells.get("J").value is not None else ""
                if i_txt == "PRECIO":
                    pcol = "I"
                elif j_txt == "PRECIO":
                    pcol = "J"
                continue

            # Salta filas leyenda o titulos de bloque sin clave SKU real
            if not f_val or f_val.upper() in ("CLAVE", "NAN") or " " in f_val or not any(ch.isdigit() for ch in f_val):
                continue
            p_cell = cells.get(pcol)
            raw_p_str = str(p_cell.value).strip() if p_cell and p_cell.value is not None else ""
            if not raw_p_str:
                continue
            try:
                pval = float(raw_p_str.replace(",", "").replace("$", "").strip())
            except ValueError:
                continue
            if pval <= 0:
                continue
            sku = clean_sku(f_val)
            if sku in seen:
                continue
            seen.add(sku)
            h_cell = cells.get("H")
            h_flag = str(h_cell.value).strip().lower() if h_cell and h_cell.value is not None else ""
            l_cell = cells.get("L")
            ficha_url = ""
            if l_cell and l_cell.hyperlink and l_cell.hyperlink.target:
                ficha_url = l_cell.hyperlink.target.strip()
            elif l_cell and l_cell.value and str(l_cell.value).strip().startswith("http"):
                ficha_url = str(l_cell.value).strip()
            else:
                ficha_url = f"https://ctonline.mx/buscar/productos?b={sku}"

            costo_mxn = pval if h_flag == "m" else pval * TIPO_CAMBIO
            p_calc = round(costo_mxn * MARGEN_OFERTA, 2)
            o_calc = p_calc
            y_calc = p_calc
            u_calc = round(costo_mxn / TIPO_CAMBIO, 2)

            items.append({
                "sku": sku,
                "full_sku": "A-" + sku,
                "sheet": sname,
                "subg": subg,
                "raw_desc": g_val,
                "h_flag": h_flag or "usd",
                "raw_p": pval,
                "costo_mxn": costo_mxn,
                "u": u_calc,
                "o": o_calc,
                "p": p_calc,
                "y": y_calc,
                "ficha_url": ficha_url,
            })
    wb.close()
    return items


def parse_intcomex_all(data_dir: str) -> List[Dict[str, Any]]:
    intc_dir = os.path.join(data_dir, "Cataloga intcomex")
    if not os.path.isdir(intc_dir):
        return []
    items: List[Dict[str, Any]] = []
    seen: Set[str] = set()
    for fp in sorted(glob.glob(os.path.join(intc_dir, "*.csv"))):
        with open(fp, "rb") as fb:
            raw = fb.read()
        enc = "utf-16" if raw.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
        text = raw.decode(enc, errors="replace")
        lines = [ln for ln in text.splitlines() if ln.strip()]
        hdr_idx = next(
            (i for i, ln in enumerate(lines[:6]) if "SKU" in ln.upper() and ("PRECIO" in ln.upper() or "CATEGOR" in ln.upper())),
            -1,
        )
        if hdr_idx < 0:
            continue
        first = lines[hdr_idx]
        delim = "\t" if "\t" in first else (";" if first.count(";") > first.count(",") else ",")
        reader = csv.DictReader(io.StringIO("\n".join(lines[hdr_idx:])), delimiter=delim)
        for row in reader:
            raw_sku = clean_sku(row.get("SKU") or row.get("Sku") or "")
            if not raw_sku or raw_sku in seen:
                continue
            seen.add(raw_sku)
            p_raw = str(row.get("Precio") or "0").replace("$", "").replace(",", "").strip()
            try:
                cost_mxn = float(p_raw)
            except ValueError:
                cost_mxn = 0.0
            nombre = clean_text(row.get("Nombre") or "")
            atrib = clean_text(row.get("Atributos") or "")
            raw_desc = f"{nombre}. {atrib}".strip(". ") if atrib else nombre
            icat = clean_text(row.get("Categoría") or row.get("Categoria") or "")
            isub = clean_text(row.get("Subcategoría") or row.get("Subcategoria") or "")
            brand = clean_text(row.get("Marca") or "").strip('" ') or "Genérica"
            disp_str = str(row.get("Disponibilidad") or "")
            stk_m = re.search(r"(\d+)", disp_str)
            stk = max(1, min(15, int(stk_m.group(1)))) if stk_m else 10
            p_calc = round(cost_mxn * MARGEN_OFERTA, 2)
            o_calc = p_calc
            y_calc = p_calc
            u_calc = round(cost_mxn / TIPO_CAMBIO, 2)
            items.append({
                "sku": raw_sku,
                "full_sku": "B-" + raw_sku,
                "icat": icat,
                "isub": isub,
                "brand": brand,
                "raw_desc": raw_desc,
                "cost_mxn": cost_mxn,
                "u": u_calc,
                "o": o_calc,
                "p": p_calc,
                "y": y_calc,
                "stk": stk,
            })
    return items


def parse_turnkey_configs_1322(cfg_path: str, old_configs: Dict[str, Dict[str, Any]]) -> List[Dict[str, Any]]:
    wb = openpyxl.load_workbook(cfg_path, data_only=True)
    out: List[Dict[str, Any]] = []
    for sname, r_idx, col, sku, title, brand in CFG_SPEC_TABLE:
        val_usd = None
        if sname in wb.sheetnames:
            raw_v = wb[sname][f"{col}{r_idx}"].value
            try:
                val_usd = float(raw_v)
            except (TypeError, ValueError):
                val_usd = None
        if val_usd and val_usd > 100:
            costo_mxn = val_usd * TIPO_CAMBIO
            p_calc = round(costo_mxn * MARGEN_OFERTA, 2)
            o_calc = p_calc
            y_calc = p_calc
            u_calc = round(val_usd, 2)
        else:
            prev = old_configs.get(sku, {})
            p_calc = float(prev.get("precio", 0) or 0)
            o_calc = p_calc
            y_calc = p_calc
            u_calc = float(prev.get("costo_neto_usd", 0) or 0)

        out.append({
            "id": sku,
            "sku": sku,
            "clave_proveedor": "A",
            "proveedor_nombre": "CT Internacional",
            "proveedor": "CT Internacional",
            "nombre": title,
            "precio": str(p_calc),
            "precio_original": str(o_calc),
            "precio_mayoreo": str(y_calc),
            "descuento_pct": "0",
            "categoria": "computadoras_ensambladas",
            "subcategoria": "Configuraciones Oficiales Turnkey",
            "marca": brand,
            "imagen": "assets/img/fachada-oficial.webp",
            "stock": "5",
            "disponible": "True",
            "estado_comercial": "disponible",
            "outlet": "False",
            "descripcion": f"{title}. {LEYENDA_LEGAL}",
            "ficha_tecnica_url": "",
            "costo_neto_usd": str(u_calc),
        })
    wb.close()
    return out


def _enrich_hw_specs(cat: str, desc_u: str) -> Dict[str, Any]:
    extra: Dict[str, Any] = {}
    if cat == "procesadores":
        if "LGA1851" in desc_u or "LGA 1851" in desc_u:
            extra.update({"socket": "LGA1851", "ram_type": "DDR5", "tdp": "125"})
        elif "LGA1700" in desc_u or "LGA 1700" in desc_u:
            extra.update({"socket": "LGA1700", "ram_type": "DDR4/DDR5", "tdp": "65"})
        elif "LGA1200" in desc_u or "LGA 1200" in desc_u:
            extra.update({"socket": "LGA1200", "ram_type": "DDR4", "tdp": "65"})
        elif "AM5" in desc_u:
            extra.update({"socket": "AM5", "ram_type": "DDR5", "tdp": "105"})
        elif "AM4" in desc_u:
            extra.update({"socket": "AM4", "ram_type": "DDR4", "tdp": "65"})
        elif "STR5" in desc_u or "THREADRIPPER" in desc_u:
            extra.update({"socket": "sTR5", "ram_type": "DDR5", "tdp": "350"})
        else:
            extra.update({"socket": "MULTI", "ram_type": "DDR4/DDR5", "tdp": "65"})
    elif cat == "tarjetas_madre":
        ram_t = "DDR5" if "DDR5" in desc_u else "DDR4"
        if "AM5" in desc_u or "B650" in desc_u or "X670" in desc_u or "X870" in desc_u or "A620" in desc_u or "B850" in desc_u:
            sock = "AM5"
        elif "AM4" in desc_u or "B550" in desc_u or "A520" in desc_u or "B450" in desc_u or "A320" in desc_u:
            sock = "AM4"
        elif "1851" in desc_u or "Z890" in desc_u or "B860" in desc_u or "H810" in desc_u:
            sock = "LGA1851"
        else:
            sock = "LGA1700"
        extra.update({"socket": sock, "ram_type": ram_t})
    elif cat in ("memorias_ram_pc", "memorias_ram_laptop", "memorias_ram_servidor"):
        extra["ram_type"] = "DDR5" if "DDR5" in desc_u else ("DDR3" if "DDR3" in desc_u else "DDR4")
    elif cat == "tarjetas_video":
        if "5090" in desc_u:
            extra["watts_req"] = "1000"
        elif "5080" in desc_u or "4080" in desc_u or "7900" in desc_u:
            extra["watts_req"] = "850"
        elif "5070" in desc_u or "4070" in desc_u or "7800" in desc_u or "7700" in desc_u:
            extra["watts_req"] = "700"
        else:
            extra["watts_req"] = "550"
    elif cat == "fuentes_energia":
        m = re.search(r"\b(\d{3,4})\s*W\b", desc_u)
        extra["watts"] = m.group(1) if m else "550"
    return extra


def regenerate_departments_and_showcase(compact: List[Dict[str, Any]], week_tag: str) -> Dict[str, Any]:
    """Particiona activos (a=0, stk>0) exclusivamente en los 67 departamentos canonicos."""
    target_dirs = [
        os.path.join(PCC_DATA_DIR, "departments"),
        os.path.join(ROOT_DATA_DIR, "departments"),
    ]
    for td in target_dirs:
        os.makedirs(td, exist_ok=True)
        for old_fn in glob.glob(os.path.join(td, "*.json")):
            os.remove(old_fn)

    by_dept: Dict[str, List[Dict[str, Any]]] = {d["id"]: [] for d in DEPARTAMENTOS}
    for p in compact:
        if p.get("a", 0) != 0 or int(p.get("stk", 0) or 0) <= 0:
            continue
        cat = p.get("c", "accesorios_perifericos")
        if cat not in DEPT_ID_SET:
            cat = "accesorios_perifericos"
            p["c"] = cat
        by_dept[cat].append(p)

    manifest_depts: Dict[str, Any] = {}
    showcase_slices: Dict[str, List[Dict[str, Any]]] = {}
    initial_showcase_items: List[Dict[str, Any]] = []
    pc_departamentos: List[Dict[str, Any]] = []
    pc_subdepartamentos: Dict[str, List[Dict[str, Any]]] = {}
    seen_showcase_skus: Set[str] = set()

    for d in DEPARTAMENTOS:
        did = d["id"]
        items = by_dept[did]
        # Showcase prioritiza articulos VECTEC o con imagen real verificada (i=1) y precio comercial sano (>= $80 MXN salvo consumibles/cables)
        ranked = sorted(
            items,
            key=lambda x: (
                0 if x.get("prov") == "VECTEC" else (1 if x.get("i", 0) == 1 else 2),
                0 if (x.get("p", 0) >= 80 or did in ("cables_adaptadores", "limpieza_mantenimiento", "etiquetas_ribbons", "garantias_polizas_servicio")) else 1,
                0 if x.get("prov") == "A" else 1,
                x.get("p", 0),
            ),
        )
        items_sorted = sorted(items, key=lambda x: (0 if x.get("i", 0) == 1 else 1, x.get("p", 0)))

        dept_slice: List[Dict[str, Any]] = []
        for it in ranked:
            if len(dept_slice) >= 4:
                break
            sku_code = it["s"]
            if sku_code in seen_showcase_skus:
                continue
            seen_showcase_skus.add(sku_code)
            sub_lbl = (it.get("subgrupo_label") or d["name"])[:60]
            showcase_entry = {
                "s": sku_code,
                "n": it["n"],
                "m": it.get("m", "VECTEC"),
                "p": it["p"],
                "o": it["o"],
                "y": it["y"],
                "u": it.get("u", 0),
                "a": 0,
                "stk": it["stk"],
                "k": it["k"],
                "c": did,
                "i": it.get("i", 0),
                "prov": it.get("prov", "A"),
                "sub": sub_lbl,
                "subgrupo_label": sub_lbl,
                "d": (it.get("d") or "")[:240],
            }
            dept_slice.append(showcase_entry)
            initial_showcase_items.append(showcase_entry)

        showcase_slices[did] = dept_slice

        pc_departamentos.append({
            "id": did,
            "name": d["name"],
            "icon": d["icon"],
            "order": d["order"],
            "count": len(items_sorted),
        })

        sub_counts: Dict[str, int] = defaultdict(int)
        for it in items_sorted:
            sl = str(it.get("subgrupo_label") or "").strip()
            if sl and len(sl) > 2 and sl != did:
                sub_counts[sl] += 1
        pc_subdepartamentos[did] = sorted(
            [{"name": k, "count": v} for k, v in sub_counts.items()],
            key=lambda x: -x["count"],
        )[:8]

        # Particionar en lotes <= 300 KB
        chunks: List[List[Dict[str, Any]]] = []
        curr: List[Dict[str, Any]] = []
        curr_bytes = 2
        for it in items_sorted:
            sz = len(json.dumps(it, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) + 1
            if curr and curr_bytes + sz > 300000:
                chunks.append(curr)
                curr = [it]
                curr_bytes = 2 + sz
            else:
                curr.append(it)
                curr_bytes += sz
        if curr or not chunks:
            chunks.append(curr)

        part_names: List[str] = []
        for idx, chunk in enumerate(chunks, 1):
            fname = f"{did}_p{idx}.json"
            part_names.append(fname)
            payload = json.dumps(chunk, ensure_ascii=False, separators=(",", ":"))
            for td in target_dirs:
                with open(os.path.join(td, fname), "w", encoding="utf-8") as f:
                    f.write(payload)

        part_paths = [f"data/departments/{pn}" for pn in part_names]
        manifest_depts[did] = {
            "id": did,
            "name": d["name"],
            "icon": d["icon"],
            "order": d["order"],
            "count": len(items_sorted),
            "files": part_paths,
            "parts": part_names,
        }

    total_active = sum(len(v) for v in by_dept.values())
    manifest_obj = {
        "version": datetime.now().strftime(f"%Y%m%d%H%M_s{week_tag}"),
        "generatedAt": datetime.now().strftime("%Y-%m-%dT%H:%M:%SZ"),
        "totalProducts": total_active,
        "total_products": total_active,
        "departmentsCount": len(DEPARTAMENTOS),
        "total_departments": len(DEPARTAMENTOS),
        "departments": manifest_depts,
    }
    for base_d in (PCC_DATA_DIR, ROOT_DATA_DIR):
        with open(os.path.join(base_d, "departments_manifest.json"), "w", encoding="utf-8") as f:
            json.dump(manifest_obj, f, indent=2, ensure_ascii=False)

    showcase_js = (
        f"// Generado automaticamente por Pipeline Maestro VECTEC Semana {week_tag} "
        f"({datetime.now().strftime('%Y-%m-%d %H:%M')})\n"
        f"window.PC_DEPARTAMENTOS = {json.dumps(pc_departamentos, ensure_ascii=False, separators=(',', ':'))};\n"
        f"window.PC_SUBDEPARTAMENTOS = {json.dumps(pc_subdepartamentos, ensure_ascii=False, separators=(',', ':'))};\n"
        f"window.CT_CATALOG_DATA_INITIAL = {json.dumps(initial_showcase_items, ensure_ascii=False, separators=(',', ':'))};\n"
        f"window.CT_SHOWCASE_SLICES = {json.dumps(showcase_slices, ensure_ascii=False, separators=(',', ':'))};\n"
    )
    for js_out in (
        os.path.join(PCC_DATA_DIR, "ct-showcase-data.js"),
        os.path.join(PCC_DIR, "js", "ct-showcase-data.js"),
        os.path.join(ROOT_DATA_DIR, "ct-showcase-data.js"),
        os.path.join(BASE_DIR, "js", "ct-showcase-data.js"),
    ):
        os.makedirs(os.path.dirname(js_out), exist_ok=True)
        with open(js_out, "w", encoding="utf-8") as f:
            f.write(showcase_js)

    update_shared_drawers_counts(manifest_depts, total_active)
    return {"total_active_partitioned": total_active, "departments": len(manifest_depts)}


def sync_boutiques_aparador(active_compact: List[Dict[str, Any]]) -> Dict[str, int]:
    """Actualiza data/catalogo_aparador_200.json y const boutiqueProducts en HTML para las 6 boutiques."""
    active_by_sku = {it["s"]: it for it in active_compact}
    vtc_builds = [it for it in active_compact if it.get("prov") == "VECTEC"]
    by_cat: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for it in active_compact:
        if it.get("prov") in ("A", "B") and it.get("i", 0) == 1 and 40 <= it.get("p", 0) <= 120000:
            by_cat[it.get("c", "accesorios_perifericos")].append(it)
    for c in by_cat:
        by_cat[c].sort(key=lambda x: (0 if x.get("prov") == "A" else 1, -x.get("i", 0), x.get("p", 0)))

    summary: Dict[str, int] = {}
    for store, affinity_cats in BOUTIQUE_STORES.items():
        store_dir = os.path.join(BASE_DIR, store)
        ap_path = os.path.join(store_dir, "data", "catalogo_aparador_200.json")
        if not os.path.exists(ap_path):
            continue
        with open(ap_path, "r", encoding="utf-8-sig") as f:
            old_ap = json.load(f)

        chosen_skus: List[str] = []
        seen_sku: Set[str] = set()
        # Conserva SKUs previos de la boutique si siguen activos, con imagen verificada y precio sano
        for entry in old_ap:
            sku = entry.get("sku") or entry.get("s") or ""
            if not sku or sku.startswith("VTC-") or sku in seen_sku:
                continue
            live = active_by_sku.get(sku)
            if live and live.get("a", 0) == 0 and live.get("stk", 0) > 0:
                chosen_skus.append(sku)
                seen_sku.add(sku)
            if len(chosen_skus) >= 200:
                break

        # Rellena huecos de cuarentena/bajas desde categorias afines de esta boutique
        if len(chosen_skus) < 200:
            idx_cat = 0
            while len(chosen_skus) < 200 and idx_cat < 300:
                added_in_round = False
                for cat in affinity_cats:
                    for cand in by_cat.get(cat, []):
                        if cand["s"] not in seen_sku:
                            chosen_skus.append(cand["s"])
                            seen_sku.add(cand["s"])
                            added_in_round = True
                            break
                    if len(chosen_skus) >= 200:
                        break
                if not added_in_round:
                    break
                idx_cat += 1

        boutique_rows: List[Dict[str, Any]] = []
        for sku in chosen_skus[:200]:
            live = active_by_sku[sku]
            raw_img_rel = (live.get("k") or [f"assets/img/{sku[2:] if sku.startswith('A-') else sku}.webp"])[0]
            abs_img = f"https://iaworldcenter-creator.github.io/vectec/{raw_img_rel}"
            boutique_rows.append({
                "sku": sku,
                "n": live["n"],
                "nombre": live["n"],
                "p": live["p"],
                "precio": live["p"],
                "o": live["o"],
                "precio_original": live["o"],
                "m": live.get("m", "VECTEC"),
                "marca": live.get("m", "VECTEC"),
                "c": live["c"],
                "categoria": live["c"],
                "img": abs_img,
                "imagen": abs_img,
                "stk": live["stk"],
                "stock": live["stk"],
                "prov": live["prov"],
                "est_com": "disponible",
                "descuento_pct": 0,
                "store": store,
                "y": live["y"],
                "precio_mayoreo": live["y"],
            })

        # Actualiza conteos en js/shared-drawers-vectec.js si existe
        # Normaliza los 8 VTC en catalogo_aparador_200 con esquema dual completo
        vtc_normalized: List[Dict[str, Any]] = []
        for it in vtc_builds:
            v_sku = it["s"]
            raw_v_img = (it.get("k") or [f"assets/img/{v_sku}.webp"])[0]
            abs_v_img = f"https://iaworldcenter-creator.github.io/vectec/{raw_v_img}"
            v_row = dict(it)
            v_row.update({
                "sku": v_sku,
                "nombre": it["n"],
                "precio": it["p"],
                "precio_original": it["o"],
                "precio_mayoreo": it["y"],
                "categoria": it["c"],
                "marca": it.get("m", "VECTEC"),
                "img": abs_v_img,
                "imagen": abs_v_img,
                "stock": it["stk"],
                "descuento_pct": 0,
                "store": store,
            })
            vtc_normalized.append(v_row)

        # data/catalogo_aparador_200.json lleva [8 VTC + 200 boutiqueProducts]
        full_ap = vtc_normalized + boutique_rows
        with open(ap_path, "w", encoding="utf-8") as f:
            json.dump(full_ap, f, indent=2, ensure_ascii=False)

        # Actualiza const boutiqueProducts = [...] O const defaultAparador200 = [...] en index.html
        html_path = os.path.join(store_dir, "index.html")
        if os.path.exists(html_path):
            with open(html_path, "r", encoding="utf-8-sig") as f:
                html_txt = f.read()
            new_arr_json = json.dumps(boutique_rows, ensure_ascii=False)
            pat = re.compile(r"const\s+(boutiqueProducts|defaultAparador200)\s*=\s*\[.*?\];")
            if pat.search(html_txt):
                new_html = pat.sub(lambda m: f"const {m.group(1)} = {new_arr_json};", html_txt, count=1)
                with open(html_path, "w", encoding="utf-8") as f:
                    f.write(new_html)
        summary[store] = len(boutique_rows)
    return summary


def _refresh_drawer_html_counts(txt: str, manifest_depts: Dict[str, Any], total_active: int, escaped: bool) -> str:
    q = r'\\"' if escaped else '"'
    txt = re.sub(
        rf"(Todas las Vitrinas</span>.{{1,260}}?font-bold{q}>)[\d,]+(</span>)",
        rf"\g<1>{total_active:,}\g<2>",
        txt,
        count=1,
        flags=re.S,
    )
    txt = re.sub(
        r"(acceder a todo el catálogo de )[\d,]+( productos:)",
        rf"\g<1>{total_active:,}\g<2>",
        txt,
        flags=re.S,
    )
    if not escaped:
        txt = re.sub(
            r"(Aparador Principal \(67 Departamentos • )[\d,]+( Productos\))",
            rf"\g<1>{total_active:,}\g<2>",
            txt,
            flags=re.S,
        )

    def _update_details_sum(m: re.Match) -> str:
        block = m.group(0)
        child_ids = re.findall(r"selectCategoryFacet\('([^']+)'\)", block)
        if not child_ids:
            return block
        real_sum = sum(int(manifest_depts.get(cid, {}).get("count", 0)) for cid in child_ids)
        return re.sub(
            rf"(text-cyan-300 font-bold{q}>(?:\\n|\s)*)[\d,]+((?:\\n|\s)*</span>)",
            rf"\g<1>{real_sum:,}\g<2>",
            block,
            count=1,
            flags=re.S,
        )

    txt = re.sub(r"<details\b.*?</details>", _update_details_sum, txt, flags=re.S)

    for did, meta in manifest_depts.items():
        cnt = int(meta.get("count", 0))
        txt = re.sub(
            rf"(selectCategoryFacet\('{re.escape(did)}'\).{{1,1600}}?text-slate-400 shrink-0{q}>\()[\d,]+(\)</span>)",
            rf"\g<1>{cnt:,}\g<2>",
            txt,
            count=1,
            flags=re.S,
        )
    return txt


def update_shared_drawers_counts(manifest_depts: Dict[str, Any], total_active: int) -> None:
    """Sincroniza los contadores hardcoded de js/shared-drawers-vectec.js y pc-custom-lab/index.html con departments_manifest.json."""
    js_path = os.path.join(BASE_DIR, "js", "shared-drawers-vectec.js")
    if os.path.exists(js_path):
        txt = open(js_path, "r", encoding="utf-8-sig").read()
        txt = _refresh_drawer_html_counts(txt, manifest_depts, total_active, escaped=True)
        with open(js_path, "w", encoding="utf-8") as f:
            f.write(txt)
    pcc_idx = os.path.join(PCC_DIR, "index.html")
    if os.path.exists(pcc_idx):
        htxt = open(pcc_idx, "r", encoding="utf-8-sig").read()
        htxt = _refresh_drawer_html_counts(htxt, manifest_depts, total_active, escaped=False)
        with open(pcc_idx, "w", encoding="utf-8") as f:
            f.write(htxt)


def sync_ecosystem_files() -> None:
    """Homologa data/, departments/ y js/ compartido en las 6 boutiques + VECTEC + pc-custom-lab."""
    repos_targets = list(BOUTIQUE_STORES.keys()) + ["VECTEC"]
    core_data_files = [
        "catalogo_maestro_compact.json",
        "inventario_maestro_buscador.json",
        "departments_manifest.json",
        "hardware_ensamble.json",
        "liquidaciones_outlet.json",
        "ct-showcase-data.js",
    ]
    shared_js_files = [
        "shared-drawers-vectec.js",
        "shared-cart-whatsapp.js",
        "shared-instant-search.js",
        "shared-product-modal.js",
        "ct-showcase-data.js",
    ]

    pcc_depts = os.path.join(PCC_DATA_DIR, "departments")
    expected_dept_jsons = {os.path.basename(f) for f in glob.glob(os.path.join(pcc_depts, "*.json"))}

    for target in repos_targets:
        t_data = os.path.join(BASE_DIR, target, "data")
        t_depts = os.path.join(t_data, "departments")
        t_js = os.path.join(BASE_DIR, target, "js")
        os.makedirs(t_depts, exist_ok=True)
        os.makedirs(t_js, exist_ok=True)
        for df in core_data_files:
            src = os.path.join(PCC_DATA_DIR, df)
            if os.path.exists(src):
                shutil.copy2(src, os.path.join(t_data, df))
        for old_fn in glob.glob(os.path.join(t_depts, "*.json")):
            if os.path.basename(old_fn) not in expected_dept_jsons:
                os.remove(old_fn)
        for jfn in expected_dept_jsons:
            shutil.copy2(os.path.join(pcc_depts, jfn), os.path.join(t_depts, jfn))
        for js_fn in shared_js_files:
            src_js = os.path.join(PCC_DIR, "js", js_fn) if js_fn == "ct-showcase-data.js" else os.path.join(BASE_DIR, "js", js_fn)
            if os.path.exists(src_js):
                shutil.copy2(src_js, os.path.join(t_js, js_fn))

    # Tambien sincroniza shared-*.js desde raiz hacia pc-custom-lab/js/
    os.makedirs(os.path.join(PCC_DIR, "js"), exist_ok=True)
    for js_fn in ("shared-drawers-vectec.js", "shared-cart-whatsapp.js", "shared-instant-search.js", "shared-product-modal.js"):
        src_js = os.path.join(BASE_DIR, "js", js_fn)
        if os.path.exists(src_js):
            shutil.copy2(src_js, os.path.join(PCC_DIR, "js", js_fn))


def main() -> int:
    t0 = time.time()
    ct_name = _find_latest_ct_file("LISTA DE PRECIOS DE CT")
    cfg_name = _find_latest_ct_file("CONFIGURACIONES")
    if not ct_name:
        print("[ERROR] No se encontro LISTA DE PRECIOS DE CT en pc-custom-lab/data")
        return 1
    ct_excel = os.path.join(PCC_DATA_DIR, ct_name)
    cfg_excel = os.path.join(PCC_DATA_DIR, cfg_name) if cfg_name else ""
    week_tag = detect_week_tag(ct_excel)
    print(f"[Maestro {week_tag}] Fuente CT: {ct_name} | Config: {cfg_name or 'N/A'}")

    # 1. Cargar catalogo previo (para cuarentena bidireccional e historico de precios)
    compact_path = os.path.join(PCC_DATA_DIR, "catalogo_maestro_compact.json")
    old_compact: List[Dict[str, Any]] = []
    if os.path.exists(compact_path):
        with open(compact_path, "r", encoding="utf-8-sig") as f:
            old_compact = json.load(f)
    old_by_sku: Dict[str, Dict[str, Any]] = {it["s"]: it for it in old_compact if it.get("s")}

    # Cargar config previas por si falta alguna hoja
    old_hw_cfg: Dict[str, Dict[str, Any]] = {}
    hw_path = os.path.join(PCC_DATA_DIR, "hardware_ensamble.json")
    if os.path.exists(hw_path):
        try:
            with open(hw_path, "r", encoding="utf-8-sig") as f:
                hw_prev = json.load(f)
            for c in hw_prev.get("configuraciones_armadas", []):
                old_hw_cfg[c["sku"]] = c
        except Exception:
            pass

    # Cargar overrides JEV semana actual si existen
    jev_overrides: Dict[str, Any] = {}
    ov_path = os.path.join(PCC_DATA_DIR, f"jev_overrides_{week_tag}.json")
    if os.path.exists(ov_path):
        with open(ov_path, "r", encoding="utf-8-sig") as f:
            jev_overrides = json.load(f)
    print(f"[Maestro {week_tag}] Overrides JEV cargados: {len(jev_overrides)}")

    # 2. Auditoria real de imagenes existentes en disco + MPN de fotos genuinas
    file_md5, bad_md5s = scan_disk_images()
    print(f"[Maestro {week_tag}] WebPs en disco: {len(file_md5):,} | Hashes placeholder/clon detectados: {len(bad_md5s)}")

    mpn_to_genuine_fn: Dict[str, str] = {}
    for it in old_compact:
        k_list = it.get("k") or []
        if not k_list:
            continue
        fn = os.path.basename(k_list[0])
        h = file_md5.get(fn)
        if h and h not in bad_md5s:
            for mpn in _extract_mpns(it.get("d", "")):
                mpn_to_genuine_fn.setdefault(mpn, fn)

    def resolve_image(sku_file: str, cat: str, desc: str) -> Tuple[List[str], int, str]:
        fn = f"{sku_file}.webp"
        wp = os.path.join(PCC_IMG_DIR, fn)
        h = file_md5.get(fn)
        if os.path.exists(wp) and h:
            if h not in bad_md5s:
                return [f"assets/img/{fn}"], 1, "verified_disk"
            return [f"assets/img/{fn}"], 0, "placeholder_or_clone_flagged_0"
        # Intentar herencia MPN de foto genuina existente en disco
        for mpn in _extract_mpns(desc):
            src_fn = mpn_to_genuine_fn.get(mpn)
            if src_fn and os.path.exists(os.path.join(PCC_IMG_DIR, src_fn)):
                shutil.copy2(os.path.join(PCC_IMG_DIR, src_fn), wp)
                file_md5[fn] = file_md5[src_fn]
                return [f"assets/img/{fn}"], 1, "mpn_inherited_genuine"
        # Sin foto real: renderiza placeholder de categoria para cero 404, pero i=0 estricto
        render_placeholder_webp(cat, wp)
        return [f"assets/img/{fn}"], 0, "assigned_category_placeholder_i0"

    # 3. Parsear CT e Intcomex
    ct_raw = parse_ct_excel_with_hyperlinks(ct_excel)
    intc_raw = parse_intcomex_all(PCC_DATA_DIR)
    print(f"[Maestro {week_tag}] Parseados fuente: CT={len(ct_raw):,} | Intcomex unicos={len(intc_raw):,}")

    # 3b. Descargar fotos reales de CT (static.ctonline.mx + Columna L) para altas nuevas sin foto genuina
    pending_ct_imgs = [
        r for r in ct_raw
        if r["full_sku"] not in old_by_sku
        and (not file_md5.get(f"{r['sku']}.webp") or file_md5.get(f"{r['sku']}.webp") in bad_md5s)
    ]
    if pending_ct_imgs and os.environ.get("VECTEC_SKIP_CT_FETCH", "0") != "1":
        ct_dl_ok = 0
        with ThreadPoolExecutor(max_workers=8) as ex:
            for sku_dl, st_dl in ex.map(_download_single_ct_image, pending_ct_imgs):
                if st_dl in ("algolia", "cdn", "col_l"):
                    fn_dl = f"{sku_dl}.webp"
                    wp_dl = os.path.join(PCC_IMG_DIR, fn_dl)
                    if os.path.exists(wp_dl):
                        with open(wp_dl, "rb") as fd:
                            file_md5[fn_dl] = hashlib.md5(fd.read()).hexdigest()
                        ct_dl_ok += 1
        print(f"[Maestro {week_tag}] Descarga fotos CT altas nuevas: {ct_dl_ok}/{len(pending_ct_imgs)} obtenidas")

    new_compact: List[Dict[str, Any]] = []
    seen_full_skus: Set[str] = set()

    stats = {
        "week": week_tag,
        "ct_parsed": len(ct_raw),
        "intc_parsed": len(intc_raw),
        "new_ct_added": 0,
        "returns_from_quarantine": [],
        "quarantined_price_anomalies": [],
        "dropped_to_quarantine": 0,
        "kept_in_quarantine": 0,
        "jev_overrides_applied": 0,
        "img_verified_1": 0,
        "img_honest_0": 0,
        "img_mpn_inherited": 0,
        "img_placeholder_assigned": 0,
    }

    # Recalcular las 8 PCs VECTEC desde sus componentes reales en Excel x 2.20
    vtc_updated = recalculate_vectec_8_builds(ct_raw, old_by_sku)
    for it in vtc_updated:
        seen_full_skus.add(it["s"])
        new_compact.append(it)

    # Procesar CT activo + detectar anomalias de precio hacia cuarentena
    for row in ct_raw:
        fsku = row["full_sku"]
        seen_full_skus.add(fsku)
        old_it = old_by_sku.get(fsku)
        title = clean_word_title(row["raw_desc"])
        desc = build_full_description(row["raw_desc"], title)

        cat = clasificar_producto_semantico(
            row["sku"], title, "", subgrupo_header=row["subg"], sheet_name=row["sheet"], desc=desc
        )
        jev_cert = 0
        ov = jev_overrides.get(fsku)
        if ov and ov.get("cat") in DEPT_ID_SET:
            cand_cat = ov["cat"]
            # Blank filler kit nunca es RAM
            if not (fsku == "A-MEMHPE470" and cand_cat.startswith("memorias_")):
                cat = cand_cat
                jev_cert = 1
                stats["jev_overrides_applied"] += 1

        old_p = float(old_it.get("p", 0) or 0) if old_it else 0.0
        anom_reason = check_ct_price_anomaly(fsku, cat, row["h_flag"], row["raw_p"], row["p"], old_p)
        k_paths, i_flag, img_stat = resolve_image(row["sku"], cat, desc)

        if i_flag == 1:
            stats["img_verified_1"] += 1
        else:
            stats["img_honest_0"] += 1
        if img_stat == "mpn_inherited_genuine":
            stats["img_mpn_inherited"] += 1
        elif img_stat == "assigned_category_placeholder_i0":
            stats["img_placeholder_assigned"] += 1

        if anom_reason:
            a_val, stk_val, est_val = 1, 0, "agotado"
            stats["quarantined_price_anomalies"].append({
                "s": fsku, "p": row["p"], "raw_p": row["raw_p"], "h": row["h_flag"],
                "c": cat, "reason": anom_reason, "n": title[:80],
            })
        else:
            a_val, stk_val, est_val = 0, 15, "disponible"
            if not old_it:
                stats["new_ct_added"] += 1
            elif old_it.get("a", 0) == 1:
                stats["returns_from_quarantine"].append({"s": fsku, "p": row["p"], "c": cat, "n": title[:80]})

        rec: Dict[str, Any] = {
            "s": fsku,
            "prov": "A",
            "prov_nom": "CT Internacional",
            "n": title,
            "c": cat,
            "m": "VECTEC",
            "p": row["p"],
            "u": row["u"],
            "o": row["o"],
            "y": row["y"],
            "d": desc,
            "stk": stk_val,
            "est_com": est_val,
            "ficha_url": row["ficha_url"],
            "a": a_val,
            "i": i_flag,
            "subgrupo_label": row["subg"],
            "k": k_paths,
        }
        if jev_cert:
            rec["jev_cert"] = 1
        new_compact.append(rec)

    # Procesar Intcomex activo + cuarentena de centinelas 999,999 / <5 MXN
    for row in intc_raw:
        fsku = row["full_sku"]
        seen_full_skus.add(fsku)
        old_it = old_by_sku.get(fsku)
        title = clean_word_title(row["raw_desc"])
        desc = build_full_description(row["raw_desc"], title)
        cat = clasificar_producto_semantico(
            fsku, title, row["brand"], intc_cat=row["icat"], intc_sub=row["isub"], desc=desc
        )
        jev_cert = 0
        ov = jev_overrides.get(fsku)
        if ov and ov.get("cat") in DEPT_ID_SET:
            cat = ov["cat"]
            jev_cert = 1
            stats["jev_overrides_applied"] += 1

        is_bad_intc = (
            (row["cost_mxn"] >= 500000 if cat == "servidores_enterprise" else row["cost_mxn"] >= 200000)
            or row["cost_mxn"] < 5.0
            or row["p"] <= 0
        )
        k_paths, i_flag, img_stat = resolve_image(fsku, cat, desc)
        if i_flag == 1:
            stats["img_verified_1"] += 1
        else:
            stats["img_honest_0"] += 1

        if is_bad_intc:
            a_val, stk_val, est_val = 1, 0, "agotado"
            stats["quarantined_price_anomalies"].append({
                "s": fsku, "p": row["p"], "raw_p": row["cost_mxn"], "h": "m",
                "c": cat, "reason": "intcomex_sentinel_or_zero", "n": title[:80],
            })
        else:
            a_val, stk_val, est_val = 0, row["stk"], "disponible"
            if old_it and old_it.get("a", 0) == 1:
                stats["returns_from_quarantine"].append({"s": fsku, "p": row["p"], "c": cat, "n": title[:80]})

        rec = {
            "s": fsku,
            "prov": "B",
            "prov_nom": "Intcomex México",
            "n": title,
            "c": cat,
            "m": row["brand"],
            "p": row["p"],
            "u": row["u"],
            "o": row["o"],
            "y": row["y"],
            "d": desc,
            "stk": stk_val,
            "est_com": est_val,
            "ficha_url": "",
            "a": a_val,
            "i": i_flag,
            "subgrupo_label": row["isub"] or row["icat"],
            "k": k_paths,
        }
        if jev_cert:
            rec["jev_cert"] = 1
        new_compact.append(rec)

    # Cuarentena bidireccional: NUNCA borrar articulos caidos de proveedor A/B ni sus fotos
    for old_it in old_compact:
        s = old_it.get("s", "")
        if not s or s in seen_full_skus:
            continue
        seen_full_skus.add(s)
        prev_a = old_it.get("a", 0)
        q_item = dict(old_it)
        q_item["a"] = 1
        q_item["stk"] = 0
        q_item["est_com"] = "agotado"
        # Reevalua i honesto sin borrar el .webp existente
        fn = os.path.basename((q_item.get("k") or [f"{s[2:] if s.startswith('A-') else s}.webp"])[0])
        h = file_md5.get(fn)
        q_item["i"] = 1 if (h and h not in bad_md5s) else 0
        if prev_a == 0:
            stats["dropped_to_quarantine"] += 1
        else:
            stats["kept_in_quarantine"] += 1
        new_compact.append(q_item)

    # 4. Escribir catalogo_maestro_compact.json en pc-custom-lab/data y data/
    compact_json_str = json.dumps(new_compact, ensure_ascii=False, separators=(",", ":"))
    for d in (PCC_DATA_DIR, ROOT_DATA_DIR):
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "catalogo_maestro_compact.json"), "w", encoding="utf-8") as f:
            f.write(compact_json_str)

    # 5. Turnkey 1322 Configuraciones + buscador + ensamble + outlet
    cfg_rows = parse_turnkey_configs_1322(cfg_excel, old_hw_cfg) if cfg_excel and os.path.exists(cfg_excel) else list(old_hw_cfg.values())
    active_items = [x for x in new_compact if x.get("a", 0) == 0 and int(x.get("stk", 0) or 0) > 0]

    buscador: List[Dict[str, Any]] = []
    for cfg in cfg_rows:
        buscador.append({
            "id": cfg["id"],
            "sku": cfg["sku"],
            "prov": "A",
            "prov_nom": "CT Internacional",
            "n": cfg["nombre"],
            "p": float(cfg["precio"]),
            "o": float(cfg["precio_original"]),
            "c": "computadoras_ensambladas",
            "m": cfg["marca"],
            "img": cfg["imagen"],
            "d": 1,
            "stk": 5,
            "est_com": "disponible",
            "ficha_url": "",
            "out": 0,
        })
    for it in active_items:
        buscador.append({
            "id": it["s"],
            "sku": it["s"],
            "prov": it["prov"],
            "prov_nom": it.get("prov_nom", "CT Internacional"),
            "n": it["n"],
            "p": it["p"],
            "o": it["o"],
            "c": it["c"],
            "m": it.get("m", "VECTEC"),
            "img": (it.get("k") or ["assets/img/fachada-oficial.webp"])[0],
            "d": 1,
            "stk": it["stk"],
            "est_com": "disponible",
            "ficha_url": it.get("ficha_url", ""),
            "out": 0,
        })
    buscador_str = json.dumps(buscador, ensure_ascii=False, separators=(",", ":"))
    for d in (PCC_DATA_DIR, ROOT_DATA_DIR):
        with open(os.path.join(d, "inventario_maestro_buscador.json"), "w", encoding="utf-8") as f:
            f.write(buscador_str)

    # Hardware ensamble PC Builder
    hw_map: Dict[str, List[Dict[str, Any]]] = {
        "procesadores": [],
        "tarjetas_madre": [],
        "memorias_ram": [],
        "almacenamiento": [],
        "tarjetas_video": [],
        "fuentes_poder": [],
        "gabinetes": [],
        "enfriamiento": [],
        "configuraciones_armadas": cfg_rows,
    }
    cat_to_hw = {
        "procesadores": "procesadores",
        "tarjetas_madre": "tarjetas_madre",
        "memorias_ram_pc": "memorias_ram",
        "tarjetas_video": "tarjetas_video",
        "fuentes_energia": "fuentes_poder",
        "gabinetes": "gabinetes",
        "enfriamiento": "enfriamiento",
        "ssds_m2_nvme": "almacenamiento",
        "discos_duros_hdd_internos": "almacenamiento",
    }
    for it in active_items:
        hk = cat_to_hw.get(it["c"])
        if not hk:
            continue
        if hk == "almacenamiento" and "SAS" in it["d"].upper():
            continue
        row_hw: Dict[str, Any] = {
            "id": it["s"],
            "sku": it["s"],
            "clave_proveedor": it["prov"],
            "proveedor_nombre": it.get("prov_nom", "CT Internacional"),
            "proveedor": it.get("prov_nom", "CT Internacional"),
            "nombre": it["n"],
            "precio": str(it["p"]),
            "precio_original": str(it["o"]),
            "precio_mayoreo": str(it["y"]),
            "descuento_pct": "0",
            "categoria": it["c"],
            "subcategoria": it.get("subgrupo_label", ""),
            "marca": it.get("m", "VECTEC"),
            "imagen": (it.get("k") or ["assets/img/fachada-oficial.webp"])[0],
            "stock": str(it["stk"]),
            "disponible": "True",
            "estado_comercial": "disponible",
            "outlet": "False",
            "descripcion": it["d"],
            "ficha_tecnica_url": it.get("ficha_url", ""),
            "costo_neto_usd": str(it["u"]),
        }
        row_hw.update(_enrich_hw_specs(it["c"], it["d"].upper()))
        hw_map[hk].append(row_hw)

    hw_str = json.dumps(hw_map, ensure_ascii=False, separators=(",", ":"))
    for d in (PCC_DATA_DIR, ROOT_DATA_DIR):
        with open(os.path.join(d, "hardware_ensamble.json"), "w", encoding="utf-8") as f:
            f.write(hw_str)

    # Liquidaciones outlet
    outlet_candidates = [
        it for it in active_items
        if it.get("prov") == "A" and it.get("i", 0) == 1 and 500 <= it["p"] <= 20000 and it["c"] not in CONSUMER_CAPPED_DEPTS
    ]
    outlet_candidates.sort(key=lambda x: -x["p"])
    outlet_rows = [
        {
            "id": it["s"],
            "sku": it["s"],
            "clave_proveedor": it["prov"],
            "proveedor_nombre": it.get("prov_nom", "CT Internacional"),
            "proveedor": it.get("prov_nom", "CT Internacional"),
            "nombre": it["n"],
            "precio": it["p"],
            "precio_original": it["o"],
            "precio_mayoreo": it["y"],
            "descuento_pct": 0,
            "categoria": it["c"],
            "subcategoria": it.get("subgrupo_label", ""),
            "marca": it.get("m", "VECTEC"),
            "imagen": it["k"][0],
            "stock": it["stk"],
            "disponible": True,
            "estado_comercial": "disponible",
            "outlet": True,
            "descripcion": it["d"],
            "ficha_tecnica_url": it.get("ficha_url", ""),
            "costo_neto_usd": it["u"],
        }
        for it in outlet_candidates[:20]
    ]
    outlet_str = json.dumps(outlet_rows, ensure_ascii=False, separators=(",", ":"))
    for d in (PCC_DATA_DIR, ROOT_DATA_DIR):
        with open(os.path.join(d, "liquidaciones_outlet.json"), "w", encoding="utf-8") as f:
            f.write(outlet_str)

    # 6. Vitrinas congruentes (67 departamentos) + 6 boutiques + homologacion 8 repositorios
    vitrina_stats = regenerate_departments_and_showcase(new_compact, week_tag)
    boutique_stats = sync_boutiques_aparador(active_items)
    sync_ecosystem_files()

    quarantined_total = sum(1 for x in new_compact if x.get("a", 0) == 1)
    stats.update({
        "total_compact": len(new_compact),
        "total_active": len(active_items),
        "total_quarantined": quarantined_total,
        "vitrina_stats": vitrina_stats,
        "boutique_stats": boutique_stats,
        "turnkey_configs_1322": len(cfg_rows),
        "elapsed_sec": round(time.time() - t0, 2),
    })

    rep_path = os.path.join(PCC_DATA_DIR, f"auditoria_{week_tag}_maestro.json")
    with open(rep_path, "w", encoding="utf-8") as f:
        json.dump(stats, f, indent=2, ensure_ascii=False)

    print(f"\n[Maestro {week_tag}] EXITO en {stats['elapsed_sec']}s")
    print(f"  Total registros (cero borrados): {stats['total_compact']:,}")
    print(f"  Activos publicos (a=0, stk>0)  : {stats['total_active']:,}")
    print(f"  En cuarentena total (a=1)      : {stats['total_quarantined']:,}")
    print(f"    - Bajas nuevas CT a cuarent. : {stats['dropped_to_quarantine']:,}")
    print(f"    - Anomalias precio a cuarent.: {len(stats['quarantined_price_anomalies']):,}")
    print(f"    - Retornos de cuarentena     : {len(stats['returns_from_quarantine']):,}")
    print(f"    - Altas nuevas CT {week_tag}      : {stats['new_ct_added']:,}")
    print(f"  Imagenes: i=1 genuinas={stats['img_verified_1']:,} (MPN heredadas={stats['img_mpn_inherited']}) | i=0 honesto={stats['img_honest_0']:,} (placeholders asignados={stats['img_placeholder_assigned']})")
    print(f"  Configs 1322 actualizadas      : {stats['turnkey_configs_1322']} | Boutiques: {boutique_stats}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
