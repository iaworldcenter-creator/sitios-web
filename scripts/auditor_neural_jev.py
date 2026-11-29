#!/usr/bin/env python3
"""
VECTEC - Auditor Neural JEV (Reusable por Semana, auto-detecta 1322+)
Conecta clasificador_jev.py (typesafe/jev-1.13 via OpenRouter Decisions API)
en modo multi-pregunta simultaneo:
  1) departamento (67 canonicos, con candidatos precisos y guardrails)
  2) precio_valido (deteccion de precios centinela 999,999, MXN sin 'm' x19.5 y saltos absurdos)
  3) descripcion_clara (deteccion de titulos/descripciones confusas, truncadas o incompletas)
"""

from __future__ import annotations

import concurrent.futures
import csv
import glob
import io
import json
import os
import re
import sys
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

import requests

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS_DIR = os.path.join(BASE_DIR, "scripts")
PCC_DATA_DIR = os.path.join(BASE_DIR, "pc-custom-lab", "data")
NEXO_SCRIPTS = r"D:\Nexo_Consola\scripts"

for p in (BASE_DIR, SCRIPTS_DIR, NEXO_SCRIPTS):
    if p not in sys.path:
        sys.path.insert(0, p)

from scripts.sincronizar_fuente_datos import (
    FACTOR_LISTA,
    TIPO_CAMBIO,
    _find_latest_ct_file,
    clean_sku,
    clean_text,
    read_xlsx_workbook,
)
from scripts.clasificador_semantico_vectec import (
    DEPARTAMENTOS_OFICIALES as DEPARTAMENTOS,
    DEPT_ID_SET,
    clasificar_producto_semantico,
)
import clasificador_jev as cj

DEPT_NAME_MAP: Dict[str, str] = {d["id"]: d["name"] for d in DEPARTAMENTOS}

# Descripciones claras para JEV criteria (evitan colisiones entre memorias, cables, POS, etc.)
DEPT_CRITERIA_HINT: Dict[str, str] = {
    "memorias_usb_pendrives": "Memoria flash USB / pendrive portátil (ej. DataTraveler, Cruzer, IronKey USB).",
    "memorias_ram_pc": "Módulo de memoria RAM UDIMM/DIMM para computadora de escritorio PC.",
    "memorias_ram_laptop": "Módulo de memoria RAM SODIMM para laptop o portátil.",
    "memorias_ram_servidor": "Módulo de memoria RAM ECC/RDIMM/LRDIMM para servidor.",
    "tarjetas_microsd": "Tarjeta de memoria flash SD, microSD, SDHC o SDXC para cámaras o celulares.",
    "ssds_m2_nvme": "Unidad de estado sólido SSD interna (M.2 NVMe o SATA 2.5 pulgadas).",
    "discos_duros_hdd_internos": "Disco duro mecánico interno HDD 3.5 o 2.5 pulgadas (incluye discos enterprise SAS/SATA).",
    "discos_duros_externos": "Unidad de almacenamiento externa portátil USB/Thunderbolt (HDD o SSD externo).",
    "diademas_headsets": "Audífonos, auriculares o diademas/headsets con o sin micrófono.",
    "bocinas_sonido": "Bocinas, altavoces, barras de sonido o bafles.",
    "monitores_pantallas": "Monitores de PC, pantallas comerciales/interactivas touch o Smart TV.",
    "proyectores_presentacion": "Proyectores multimedia, videoproyectores o pantallas Laser TV / murales de proyección.",
    "impresoras_multifuncionales": "Impresoras de oficina, multifuncionales láser o de inyección de tinta (no térmicas POS).",
    "escaneres_digitalizadores": "Escáneres de documentos ADF o cama plana de oficina (no lectores de código de barras POS).",
    "punto_de_venta": "Equipos de punto de venta POS: lectores de código de barras, impresoras térmicas de tickets/etiquetas/brazaletes, rotuladores, cajones, terminales.",
    "routers_access_points": "Routers inalámbricos, Access Points WiFi, sistemas Mesh o Firewalls físicos NGFW.",
    "switches_red": "Switches Ethernet de red administrables o no administrables, PoE.",
    "antenas_radioenlaces": "Antenas y radios inalámbricos punto a punto o multipunto para exteriores.",
    "fibra_optica_transceivers": "Transceivers ópticos SFP/SFP+/QSFP, cables DAC SFP+ y fibra óptica.",
    "cables_adaptadores": "Cables HDMI, USB, DisplayPort, VGA, energía/poder y adaptadores de video/datos (no bobinas UTP ni SFP+).",
    "cableado_estructurado": "Bobinas UTP, patch cords RJ45, jacks, faceplates, patch panels.",
    "soportes_ergonomia": "Soportes articulados, bases para monitor/laptop/TV y ergonomía.",
    "teclados": "Teclados de escritorio o gamer (solo teclado, sin mouse ni POS).",
    "ratones_mouse": "Ratones / mouse ópticos, gamer o inalámbricos.",
    "mini_pcs_nuc": "Mini PCs ultracompactas, NUCs, Mac Mini o módulos OPS de cómputo para pantallas.",
    "control_acceso_biometricos": "Control de acceso, biométricos, lectores de huella Digital Persona/U.R.U., detectores de metal, chapas.",
    "antivirus_seguridad_digital": "Antivirus, licencias de seguridad digital, certificados SSL y suscripciones NGFW/IPS.",
    "ofimatica_productividad": "Suites y licencias de oficina Microsoft 365, Office, AutoCAD, Visio.",
    "cargadores_baterias_powerbanks": "Cargadores USB/laptop, eliminadores de corriente, baterías y power banks.",
    "no_breaks_ups": "No-Breaks, sistemas UPS de respaldo de energía.",
    "tintas_cartuchos": "Botellas y cartuchos de tinta líquida (no tóner láser).",
    "toners_laser": "Cartuchos de tóner láser, tambores fotoconductores y unidades de imagen.",
    "servidores_enterprise": "Servidores torre o rack enterprise, arreglos de almacenamiento NAS/SAN.",
    "accesorios_perifericos": "Accesorios generales de cómputo o misceláneos sin categoría dedicada (ej. refacciones menores, papel fotográfico, línea blanca).",
}

PREFIX_CANDIDATES: Dict[str, List[str]] = {
    "MEM": ["memorias_ram_pc", "memorias_ram_laptop", "memorias_ram_servidor", "memorias_usb_pendrives", "tarjetas_microsd", "accesorios_perifericos"],
    "USB": ["memorias_usb_pendrives", "cables_adaptadores", "hubs_docks_estaciones", "accesorios_perifericos"],
    "DDU": ["discos_duros_hdd_internos", "discos_duros_externos", "ssds_m2_nvme", "servidores_enterprise"],
    "SSD": ["ssds_m2_nvme", "discos_duros_externos", "discos_duros_hdd_internos", "accesorios_perifericos"],
    "ACC": ["soportes_ergonomia", "cables_adaptadores", "cargadores_baterias_powerbanks", "monitores_pantallas", "mini_pcs_nuc", "routers_access_points", "accesorios_perifericos"],
    "CAB": ["cables_adaptadores", "cableado_estructurado", "fibra_optica_transceivers", "accesorios_perifericos"],
    "ACP": ["routers_access_points", "antenas_radioenlaces", "switches_red", "cargadores_baterias_powerbanks", "accesorios_perifericos"],
    "ROU": ["routers_access_points", "antenas_radioenlaces", "switches_red", "accesorios_perifericos"],
    "FIR": ["routers_access_points", "antivirus_seguridad_digital", "garantias_polizas_servicio", "accesorios_perifericos"],
    "SWT": ["switches_red", "fibra_optica_transceivers", "routers_access_points", "accesorios_perifericos"],
    "IMP": ["impresoras_multifuncionales", "punto_de_venta", "plotters_gran_formato", "escaneres_digitalizadores", "accesorios_perifericos"],
    "SCA": ["escaneres_digitalizadores", "punto_de_venta", "accesorios_perifericos"],
    "ROT": ["punto_de_venta", "etiquetas_ribbons", "impresoras_multifuncionales", "accesorios_perifericos"],
    "SOF": ["ofimatica_productividad", "antivirus_seguridad_digital", "software_contable_administrativo", "punto_de_venta", "control_acceso_biometricos", "accesorios_perifericos"],
    "SER": ["servidores_enterprise", "antivirus_seguridad_digital", "garantias_polizas_servicio", "accesorios_perifericos"],
    "LTV": ["proyectores_presentacion", "monitores_pantallas", "accesorios_perifericos"],
    "TEC": ["teclados", "combos_teclado_mouse", "gaming_consolas_sillas", "accesorios_perifericos"],
    "MOU": ["ratones_mouse", "combos_teclado_mouse", "accesorios_perifericos"],
    "REL": ["ratones_mouse", "cargadores_baterias_powerbanks", "cables_adaptadores", "accesorios_perifericos"],
    "AUD": ["diademas_headsets", "bocinas_sonido", "microfonos", "accesorios_perifericos"],
    "DIA": ["diademas_headsets", "accesorios_perifericos"],
    "BOC": ["bocinas_sonido", "diademas_headsets", "accesorios_perifericos"],
}


def detect_week_tag(excel_path: str) -> str:
    m = re.search(r"(\d{4})\s+LISTA DE PRECIOS", os.path.basename(excel_path), re.IGNORECASE)
    return m.group(1) if m else "latest"


def read_intcomex_csvs(data_dir: str) -> List[Dict[str, Any]]:
    intc_dir = os.path.join(data_dir, "Cataloga intcomex")
    if not os.path.isdir(intc_dir):
        return []
    out: List[Dict[str, Any]] = []
    seen_skus = set()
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
            if not raw_sku or raw_sku in seen_skus:
                continue
            seen_skus.add(raw_sku)
            p_raw = str(row.get("Precio") or "0").replace("$", "").replace(",", "").strip()
            try:
                cost_mxn = float(p_raw)
            except ValueError:
                cost_mxn = 0.0
            o_calc = round(cost_mxn * FACTOR_LISTA, 2)
            p_calc = round(o_calc * 0.75, 2)
            nombre = clean_text(row.get("Nombre") or "")
            atrib = clean_text(row.get("Atributos") or "")
            desc = f"{nombre}. {atrib}".strip(". ") if atrib else nombre
            icat = clean_text(row.get("Categoría") or row.get("Categoria") or "")
            isub = clean_text(row.get("Subcategoría") or row.get("Subcategoria") or "")
            brand = clean_text(row.get("Marca") or "").strip('" ')
            cat = clasificar_producto_semantico(
                "B-" + raw_sku, desc[:140], brand, intc_cat=icat, intc_sub=isub, desc=desc
            )
            out.append({
                "full_sku": "B-" + raw_sku,
                "raw_sku": raw_sku,
                "prov": "B",
                "sheet": f"INTCOMEX/{os.path.basename(fp)}",
                "subg": f"{icat} / {isub}",
                "brand": brand,
                "desc": desc,
                "h_flag": "m",
                "raw_price": cost_mxn,
                "p_calc": p_calc,
                "o_calc": o_calc,
                "local_cat": cat,
                "source_bucket": [],
            })
    return out


def read_ct_excel(excel_path: str) -> List[Dict[str, Any]]:
    sheets = read_xlsx_workbook(excel_path)
    out: List[Dict[str, Any]] = []
    seen = set()
    for sname, rows in sheets.items():
        if sname in ["LISTA DE PRECIOS", "INDICE", "DIRECTORIO", "DIRECTORIO DE COORDINADORES"]:
            continue
        pcol = "J"
        subg = sname
        for _, cells in rows:
            f_val = str(cells.get("F", "")).strip()
            g_val = clean_text(cells.get("G", ""))
            if f_val.upper() == "CLAVE" and g_val:
                subg = g_val
                if str(cells.get("I", "")).strip().upper() == "PRECIO":
                    pcol = "I"
                elif str(cells.get("J", "")).strip().upper() == "PRECIO":
                    pcol = "J"
                continue
            # Salta leyendas/encabezados no-SKU ("Tenemos todos los Motherboards...", "CLAVES:")
            if not f_val or f_val.upper() in ("CLAVE", "NAN") or " " in f_val or not any(c.isdigit() for c in f_val):
                continue
            raw_p = str(cells.get(pcol, "")).strip()
            if not raw_p:
                continue
            try:
                pval = float(raw_p.replace(",", "").replace("$", "").strip())
            except ValueError:
                continue
            if pval <= 0:
                continue
            sku = clean_sku(f_val)
            if sku in seen:
                continue
            seen.add(sku)
            h_flag = str(cells.get("H", "")).strip().lower()
            costo_mxn = pval if h_flag == "m" else pval * TIPO_CAMBIO
            o_calc = round(costo_mxn * FACTOR_LISTA, 2)
            p_calc = round(o_calc * 0.75, 2)
            cat = clasificar_producto_semantico(
                sku, g_val[:140], "", sheet_name=sname, subgrupo_header=subg, desc=g_val
            )
            out.append({
                "full_sku": "A-" + sku,
                "raw_sku": sku,
                "prov": "A",
                "sheet": sname,
                "subg": subg,
                "brand": "",
                "desc": g_val,
                "h_flag": h_flag or "usd",
                "raw_price": pval,
                "p_calc": p_calc,
                "o_calc": o_calc,
                "local_cat": cat,
                "source_bucket": [],
            })
    return out


def build_candidates(item: Dict[str, Any]) -> List[str]:
    sku = item["raw_sku"]
    p3 = sku[:3]
    du = f"{item['sheet']} {item['subg']} {item['desc']}".upper()
    cands: List[str] = [item["local_cat"]]
    for c in PREFIX_CANDIDATES.get(p3, []):
        if c not in cands:
            cands.append(c)
    if any(k in du for k in ("USB", "PENDRIVE", "FLASH", "IRONKEY")):
        cands.append("memorias_usb_pendrives")
    if any(k in du for k in ("DDR3", "DDR4", "DDR5", "SODIMM", "UDIMM", "RDIMM", "ECC")):
        cands.extend(["memorias_ram_pc", "memorias_ram_laptop", "memorias_ram_servidor"])
    if any(k in du for k in ("MICROSD", "SDXC", "SDHC")):
        cands.append("tarjetas_microsd")
    if any(k in du for k in ("SSD", "NVME", "M.2")):
        cands.extend(["ssds_m2_nvme", "discos_duros_externos"])
    if any(k in du for k in ("MONITOR", "PANTALLA", "TOUCH")):
        cands.extend(["monitores_pantallas", "proyectores_presentacion", "soportes_ergonomia"])
    if any(k in du for k in ("PROYECTOR", "LASER TV", "LASER CINEMA")):
        cands.append("proyectores_presentacion")
    if any(k in du for k in ("IMPRESORA", "MULTIFUNCIONAL", "ECOTANK", "LASERJET")):
        cands.extend(["impresoras_multifuncionales", "punto_de_venta"])
    if any(k in du for k in ("ESCANER", "ESCÁNER", "SCANNER", "CODIGO DE BARRAS", "CÓDIGO DE BARRAS")):
        cands.extend(["escaneres_digitalizadores", "punto_de_venta"])
    if any(k in du for k in ("AUDIFONO", "AUDÍFONO", "HEADSET", "DIADEMA", "JBL QUANTUM", "BOCINA", "SPEAKER")):
        cands.extend(["diademas_headsets", "bocinas_sonido"])
    if any(k in du for k in ("ROUTER", "ACCESS POINT", "WIFI", "FIREWALL")):
        cands.extend(["routers_access_points", "switches_red", "antivirus_seguridad_digital"])
    if any(k in du for k in ("TECLADO", "MOUSE", "RATÓN", "RATON")):
        cands.extend(["teclados", "ratones_mouse", "combos_teclado_mouse"])
    if "accesorios_perifericos" not in cands:
        cands.append("accesorios_perifericos")
    # Deduplicate preserving order, valid DEPT_ID_SET only, cap at 8
    dedup: List[str] = []
    for c in cands:
        if c in DEPT_ID_SET and c not in dedup:
            dedup.append(c)
        if len(dedup) >= 8:
            break
    if len(dedup) < 2:
        dedup.append("servidores_enterprise" if dedup[0] == "accesorios_perifericos" else "accesorios_perifericos")
    return dedup


_TLS = threading.local()


def _get_session() -> requests.Session:
    sess = getattr(_TLS, "session", None)
    if sess is None:
        sess = requests.Session()
        _TLS.session = sess
    return sess


def is_safe_override(item: Dict[str, Any], new_cat: str) -> Tuple[bool, str]:
    old_cat = item["local_cat"]
    if new_cat == old_cat or new_cat not in DEPT_ID_SET:
        return False, "same_or_invalid"
    du = item["desc"].upper()
    # Guardrails estrictos anti-mezcla de memorias
    if new_cat in ("memorias_ram_pc", "memorias_ram_laptop", "memorias_ram_servidor"):
        if any(k in du for k in ("KIT EN BLANCO", "BLANK", "ESPACIOS DE MEMORIA SIN OCUPAR")):
            return False, "guard_blank_dimm_filler"
        if not any(k in du for k in ("DDR", "DIMM", "SODIMM", "UDIMM", "RDIMM", "ECC", "TRUDDR")):
            return False, "guard_no_ddr_for_ram"
        if any(k in du for k in ("PENDRIVE", "DATATRAVELER", "IRONKEY", "MICROSD", "SDXC")):
            return False, "guard_usb_sd_not_ram"
    if new_cat == "memorias_usb_pendrives":
        if any(k in du for k in ("DDR3", "DDR4", "DDR5", "DIMM", "SODIMM", "UDIMM", "RDIMM", "ECC")):
            return False, "guard_ram_not_usb"
        if not any(k in du for k in ("USB", "PENDRIVE", "FLASH", "DATATRAVELER", "DT ", "CRUZER", "IRONKEY", "OTG")):
            return False, "guard_no_usb_kw"
    if new_cat == "tarjetas_microsd":
        if not any(k in du for k in ("MICROSD", "MICRO SD", "SDHC", "SDXC", "SECURE DIGITAL", "SD CARD", "TARJETA DE MEMORIA")):
            return False, "guard_no_sd_kw"
    # Never downgrade explicit hardware into generic accesorios if SKU starts with CPU/MEM/MON/PRO/IMP/ROU/SWT
    if new_cat == "accesorios_perifericos" and item["raw_sku"][:3] in ("CPU", "MON", "PRO", "ROU", "SWT", "NBK", "UPS", "LAP", "SCA"):
        if not any(k in du for k in ("CABLE", "SOPORTE", "BASE", "FUNDA", "BATERIA", "BATERÍA", "LAMPARA", "LÁMPARA", "KIT DE MANTENIMIENTO", "BLANK")):
            return False, "guard_prevent_downgrade_hw"
    return True, "ok"


def query_jev_multi(item: Dict[str, Any], api_key: str, session: Optional[requests.Session] = None) -> Dict[str, Any]:
    http = session or _get_session()
    cands = build_candidates(item)
    criteria_dept = {c: DEPT_CRITERIA_HINT.get(c, DEPT_NAME_MAP.get(c, c)) for c in cands}
    currency_note = "MXN directo (clave h='m')" if item["h_flag"] == "m" else f"USD x {TIPO_CAMBIO} (clave h='{item['h_flag']}')"
    state_str = (
        f"SKU: {item['full_sku']} | Proveedor: {item['prov']} | Hoja/Grupo: {item['sheet']} > {item['subg']} | "
        f"Moneda fuente: {currency_note} | Costo base: {item['raw_price']:.2f} | "
        f"Precio venta calculado MXN: ${item['p_calc']:,.2f} | Precio lista tachado MXN: ${item['o_calc']:,.2f} | "
        f"Departamento actual local: {item['local_cat']} | Descripcion: {item['desc'][:420]}"
    )
    payload = {
        "model": cj.DEFAULT_MODEL,
        "state": state_str,
        "questions": {
            "departamento": {
                "type": "choice",
                "choices": cands,
                "criteria": criteria_dept,
            },
            "precio_valido": {
                "type": "choice",
                "choices": ["precio_coherente", "precio_absurdo_o_inflado"],
                "criteria": {
                    "precio_coherente": "El precio venta MXN es realista y acorde al equipo descrito.",
                    "precio_absurdo_o_inflado": "Precio absurdo o inflado por error: centinela 999999 ($1.6M), accesorio/audifono/cable/RAM/disco consumidor carisimo por falta de clave 'm' en Excel (multiplicado x19.5) o costo cercano a $0.",
                },
            },
            "descripcion_clara": {
                "type": "choice",
                "choices": ["clara_y_completa", "incompleta_o_confusa"],
                "criteria": {
                    "clara_y_completa": "Identifica claramente marca, tipo de producto y modelo/capacidad sin texto roto ni ambiguo.",
                    "incompleta_o_confusa": "Descripcion excesivamente corta (<25 chars), criptica, ambigua o sin indicar que tipo de articulo es.",
                },
            },
        },
    }
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    last_err = None
    for attempt in range(3):
        try:
            r = http.post(cj.OPENROUTER_DECISIONS_URL, headers=headers, json=payload, timeout=25)
            if r.status_code == 200:
                data = r.json()
                ans = data.get("answers", {})
                dep = ans.get("departamento", {})
                prc = ans.get("precio_valido", {})
                dsc = ans.get("descripcion_clara", {})
                return {
                    "ok": True,
                    "sku": item["full_sku"],
                    "local_cat": item["local_cat"],
                    "jev_cat": dep.get("choice", item["local_cat"]),
                    "jev_cat_conf": float(dep.get("confidence", 0.0)),
                    "precio_valido": prc.get("choice", "precio_coherente"),
                    "precio_conf": float(prc.get("confidence", 0.0)),
                    "desc_clara": dsc.get("choice", "clara_y_completa"),
                    "desc_conf": float(dsc.get("confidence", 0.0)),
                    "p_calc": item["p_calc"],
                    "h_flag": item["h_flag"],
                    "raw_price": item["raw_price"],
                    "buckets": item["source_bucket"],
                    "desc": item["desc"][:140],
                }
            last_err = f"HTTP {r.status_code}: {r.text[:160]}"
            if r.status_code in (429, 502, 503, 504):
                time.sleep(1.5 * (attempt + 1))
                continue
            break
        except Exception as exc:
            last_err = str(exc)
            time.sleep(1.0)
    return {
        "ok": False,
        "sku": item["full_sku"],
        "local_cat": item["local_cat"],
        "error": last_err,
        "buckets": item["source_bucket"],
    }


def main() -> int:
    t0 = time.time()
    api_key = cj.obtener_openrouter_api_key()
    if not api_key:
        print("[ERROR] No se encontro OPENROUTER_API_KEY en D:\\Nexo_Consola\\.env ni entorno.")
        return 1

    ct_name = _find_latest_ct_file("LISTA DE PRECIOS DE CT")
    ct_excel = os.path.join(PCC_DATA_DIR, ct_name) if ct_name else ""
    if not ct_excel or not os.path.exists(ct_excel):
        print("[ERROR] No se encontro archivo LISTA DE PRECIOS DE CT en pc-custom-lab/data.")
        return 1
    week_tag = detect_week_tag(ct_excel)
    print(f"[JEV Auditor] Archivo fuente CT: {os.path.basename(ct_excel)} (semana={week_tag})")

    compact_path = os.path.join(PCC_DATA_DIR, "catalogo_maestro_compact.json")
    old_by_sku: Dict[str, Dict[str, Any]] = {}
    if os.path.exists(compact_path):
        with open(compact_path, "r", encoding="utf-8-sig") as f:
            for it in json.load(f):
                s = it.get("s", "")
                if s:
                    old_by_sku[s] = it
                    old_by_sku[clean_sku(s)] = it

    ct_items = read_ct_excel(ct_excel)
    intc_items = read_intcomex_csvs(PCC_DATA_DIR)
    all_items = ct_items + intc_items
    print(f"[JEV Auditor] Parseados: CT={len(ct_items):,} | Intcomex unicos={len(intc_items):,}")

    # Seleccion de colas de riesgo
    queue_map: Dict[str, Dict[str, Any]] = {}

    def enqueue(it: Dict[str, Any], reason: str) -> None:
        k = it["full_sku"]
        if k not in queue_map:
            queue_map[k] = dict(it)
            queue_map[k]["source_bucket"] = []
        if reason not in queue_map[k]["source_bucket"]:
            queue_map[k]["source_bucket"].append(reason)

    for it in all_items:
        old = old_by_sku.get(it["full_sku"]) or old_by_sku.get(it["raw_sku"])
        du = it["desc"].upper()
        p = it["p_calc"]
        p3 = it["raw_sku"][:3]

        if it["prov"] == "A":
            if not old:
                enqueue(it, "ct_nuevo_1322")
            elif old.get("a", 0) == 1:
                enqueue(it, "ct_retorno_cuarentena")
            old_p = float(old.get("p", 0) or 0) if old else 0.0
            if old_p > 0 and (p / old_p >= 2.0 or p / old_p <= 0.45):
                enqueue(it, "oscilacion_extrema")
            if it["h_flag"] != "m" and p >= 30000:
                if it["local_cat"] not in ("servidores_enterprise", "computadoras_ensambladas", "laptops_portatiles", "proyectores_presentacion"):
                    enqueue(it, "precio_alto_sin_m")
                elif p >= 120000:
                    enqueue(it, "precio_enterprise_muy_alto")
            if p >= 250000:
                enqueue(it, "precio_alto_general")

        if it["prov"] == "B":
            if p >= 150000 or it["raw_price"] < 5 or it["raw_price"] >= 180000:
                enqueue(it, "intcomex_outlier_precio")
            if it["local_cat"].startswith("memorias_") or it["local_cat"] in ("tarjetas_microsd", "ssds_m2_nvme", "discos_duros_externos"):
                if any(k in du for k in ("USB", "DDR", "DIMM", "MICROSD", "IRONKEY", "SDHC", "SDXC")):
                    enqueue(it, "intcomex_memoria_riesgo")

        # Chequeo de colision memoria/storage en ambos proveedores
        if p3 == "MEM" or any(k in du for k in ("MEMORIA USB", "PENDRIVE", "SODIMM", "RDIMM", "LRDIMM", "IRONKEY", "TRUDDR")):
            if it["local_cat"] in ("accesorios_perifericos", "cables_adaptadores", "hubs_docks_estaciones"):
                enqueue(it, "memoria_en_accesorios")
            elif it["local_cat"].startswith("memorias_") and ("USB" in du and "DDR" in du):
                enqueue(it, "memoria_mixta_usb_ddr")

        # Residuales sospechosos en accesorios_perifericos
        if it["local_cat"] == "accesorios_perifericos":
            if p3 in ("ACP", "CAB", "FIR", "IMP", "ROU", "SWT", "SCA", "CPU", "MOT", "CDR", "ROT", "LTV", "MES", "REL", "SOF", "TEC", "MOU", "DIA", "AUD", "BOC"):
                enqueue(it, "residual_hardware_en_accesorios")
            elif p3 == "ACC" and any(k in du for k in ("MONITOR INTERACTIVO", "PANTALLA INTERACTIVA", "MODULO OPS", "MÓDULO OPS", "BENQ OPS", "IMPRESORA", "ROUTER", "ACCESS POINT", "DIADEMA", "HEADSET")):
                enqueue(it, "acc_hardware_posible")

        # Descripciones muy cortas o potencialmente cripticas/rotas
        if len(it["desc"]) < 26 or "\ufffd" in it["desc"] or it["desc"].endswith("..."):
            enqueue(it, "descripcion_corta_o_rota")

    queue = list(queue_map.values())
    print(f"[JEV Auditor] Cola priorizada para JEV ({cj.DEFAULT_MODEL}): {len(queue):,} articulos unicos.")

    results: List[Dict[str, Any]] = []
    errors = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=12) as pool:
        futs = {pool.submit(query_jev_multi, it, api_key): it for it in queue}
        for i, fut in enumerate(concurrent.futures.as_completed(futs), 1):
            res = fut.result()
            results.append(res)
            if not res.get("ok"):
                errors += 1
            if i % 100 == 0 or i == len(queue):
                print(f"  [JEV] {i}/{len(queue)} procesados ({errors} err)")

    overrides: Dict[str, Dict[str, Any]] = {}
    blocked_overrides: List[Dict[str, Any]] = []
    flagged_prices: List[Dict[str, Any]] = []
    flagged_descs: List[Dict[str, Any]] = []

    by_sku_item = {it["full_sku"]: it for it in all_items}
    for r in results:
        if not r.get("ok"):
            continue
        sku = r["sku"]
        item = by_sku_item[sku]
        if r["jev_cat"] != r["local_cat"] and r["jev_cat_conf"] >= 0.72:
            safe, reason = is_safe_override(item, r["jev_cat"])
            if safe:
                overrides[sku] = {
                    "cat": r["jev_cat"],
                    "local_cat": r["local_cat"],
                    "confidence": r["jev_cat_conf"],
                    "buckets": r["buckets"],
                    "desc": r["desc"],
                }
            else:
                blocked_overrides.append({
                    "sku": sku,
                    "from": r["local_cat"],
                    "to": r["jev_cat"],
                    "conf": r["jev_cat_conf"],
                    "blocked_by": reason,
                    "desc": r["desc"],
                })
        if r["precio_valido"] == "precio_absurdo_o_inflado" and r["precio_conf"] >= 0.60:
            flagged_prices.append({
                "sku": sku,
                "p_calc": r["p_calc"],
                "raw_price": r["raw_price"],
                "h_flag": r["h_flag"],
                "conf": r["precio_conf"],
                "cat": overrides.get(sku, {}).get("cat", r["local_cat"]),
                "buckets": r["buckets"],
                "desc": r["desc"],
            })
        if r["desc_clara"] == "incompleta_o_confusa" and r["desc_conf"] >= 0.65:
            flagged_descs.append({
                "sku": sku,
                "conf": r["desc_conf"],
                "len": len(item["desc"]),
                "desc": item["desc"],
            })

    flagged_prices.sort(key=lambda x: x["p_calc"], reverse=True)

    ov_path = os.path.join(PCC_DATA_DIR, f"jev_overrides_{week_tag}.json")
    audit_dp_path = os.path.join(PCC_DATA_DIR, f"jev_desc_price_audit_{week_tag}.json")
    rep_path = os.path.join(PCC_DATA_DIR, f"reporte_jev_{week_tag}.json")

    with open(ov_path, "w", encoding="utf-8") as f:
        json.dump(overrides, f, indent=2, ensure_ascii=False)
    with open(audit_dp_path, "w", encoding="utf-8") as f:
        json.dump(
            {
                "week": week_tag,
                "model": cj.DEFAULT_MODEL,
                "flagged_prices_count": len(flagged_prices),
                "flagged_prices": flagged_prices,
                "flagged_descs_count": len(flagged_descs),
                "flagged_descs": flagged_descs[:150],
            },
            f,
            indent=2,
            ensure_ascii=False,
        )
    with open(rep_path, "w", encoding="utf-8") as f:
        json.dump(
            {
                "week": week_tag,
                "model": cj.DEFAULT_MODEL,
                "elapsed_sec": round(time.time() - t0, 2),
                "ct_valid_count": len(ct_items),
                "intcomex_valid_count": len(intc_items),
                "jev_audited_count": len(queue),
                "jev_ok_count": sum(1 for r in results if r.get("ok")),
                "jev_error_count": errors,
                "overrides_applied_count": len(overrides),
                "blocked_overrides_count": len(blocked_overrides),
                "blocked_overrides_sample": blocked_overrides[:30],
                "flagged_prices_count": len(flagged_prices),
                "flagged_descs_count": len(flagged_descs),
            },
            f,
            indent=2,
            ensure_ascii=False,
        )

    print(f"\n[JEV Auditor] COMPLETO en {time.time() - t0:.1f}s")
    print(f"  Overrides aceptados : {len(overrides)} -> {ov_path}")
    print(f"  Overrides bloqueados: {len(blocked_overrides)}")
    print(f"  Precios absurd JEV  : {len(flagged_prices)}")
    print(f"  Desc incompletas JEV: {len(flagged_descs)}")
    print("\nTop 20 precios marcados por JEV:")
    for fp in flagged_prices[:20]:
        print(f"  {fp['sku']:16s} | ${fp['p_calc']:12,.2f} (h={fp['h_flag']}, conf={fp['conf']:.2f}) | {fp['desc'][:65]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
