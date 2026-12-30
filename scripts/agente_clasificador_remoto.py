#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
VECTEC - 18 Agentes Especializados de Clasificacion, Precios y Auditoria Adversarial
Ejecutable de forma individual (--departamento <id>) o completa (--departamento all).
Bloqueante: devuelve codigo de salida != 0 si detecta cualquier regresion,
fuga de cuarentena, precio absurdo, corte a mitad de palabra, mezcla de memorias
o desajuste entre particiones, buscador y vitrinas.
"""

from __future__ import annotations

import argparse
import glob
import hashlib
import json
import os
import re
import sys
from typing import Any, Dict, List, Tuple

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS_DIR = os.path.join(BASE_DIR, "scripts")
PCC_DATA_DIR = os.path.join(BASE_DIR, "pc-custom-lab", "data")
ROOT_DATA_DIR = os.path.join(BASE_DIR, "data")
PCC_IMG_DIR = os.path.join(BASE_DIR, "pc-custom-lab", "assets", "img")

for p in (BASE_DIR, SCRIPTS_DIR):
    if p not in sys.path:
        sys.path.insert(0, p)

from scripts.clasificador_semantico_vectec import DEPT_ID_SET
from scripts.sincronizar_fuente_datos import (
    FACTOR_LISTA,
    MARGEN_OFERTA,
    TIPO_CAMBIO,
    _find_latest_ct_file,
    clean_sku,
    read_xlsx_workbook,
)

AGENT_DOMAINS: Dict[str, List[str]] = {
    "01-procesadores-cpus": ["procesadores"],
    "02-tarjetas-madre": ["tarjetas_madre"],
    "03-memorias-ram-pc-laptop": [
        "memorias_ram_pc",
        "memorias_ram_laptop",
        "memorias_ram_servidor",
    ],
    "04-almacenamiento-ssds-nvme": [
        "ssds_m2_nvme",
        "discos_duros_hdd_internos",
        "discos_duros_externos",
        "tarjetas_microsd",
        "memorias_usb_pendrives",
    ],
    "05-tarjetas-video-gpus": ["tarjetas_video"],
    "06-fuentes-poder-gabinetes": ["fuentes_energia", "gabinetes"],
    "07-enfriamiento-disipadores": ["enfriamiento"],
    "08-laptops-portatiles": [
        "laptops_portatiles",
        "mini_pcs_nuc",
        "computadoras_ensambladas",
        "computadoras_all_in_one",
        "smartphones_celulares",
        "tablets_ipads",
        "smartwatches_wearables",
    ],
    "09-monitores-pantallas": [
        "monitores_pantallas",
        "proyectores_presentacion",
        "soportes_ergonomia",
    ],
    "10-redes-switches-routers": [
        "switches_red",
        "routers_access_points",
        "antenas_radioenlaces",
        "cableado_estructurado",
        "fibra_optica_transceivers",
        "telefonia_conmutadores",
    ],
    "11-impresoras-tintas-toners": [
        "impresoras_multifuncionales",
        "toners_laser",
        "tintas_cartuchos",
        "plotters_gran_formato",
        "etiquetas_ribbons",
        "escaneres_digitalizadores",
    ],
    "12-seguridad-cctv-biometricos": [
        "camaras_seguridad_cctv",
        "grabadores_dvr_nvr",
        "control_acceso_biometricos",
        "alarmas_sensores_seguridad",
    ],
    "13-accesorios-teclados-mouse": [
        "teclados",
        "ratones_mouse",
        "combos_teclado_mouse",
        "diademas_headsets",
        "bocinas_sonido",
        "microfonos",
        "webcams_videoconferencia",
        "cables_adaptadores",
        "mochilas_fundas_maletines",
        "hubs_docks_estaciones",
        "herramientas_servicio_tecnico",
        "candados_seguridad_laptop",
        "limpieza_mantenimiento",
        "gaming_consolas_sillas",
        "climatizacion_aires_acondicionados",
        "accesorios_perifericos",
    ],
    "14-punto-de-venta-scanners": ["punto_de_venta"],
    "15-servidores-racks-enterprise": [
        "servidores_enterprise",
        "racks_gabinetes_servidor",
    ],
    "16-energia-ups-reguladores": [
        "no_breaks_ups",
        "reguladores_voltaje",
        "cargadores_baterias_powerbanks",
    ],
    "17-ensambles-turnkey-vectec": [
        "sistemas_operativos",
        "ofimatica_productividad",
        "software_contable_administrativo",
        "antivirus_seguridad_digital",
        "garantias_polizas_servicio",
    ],
    "18-cruce-intcomex-y-cuarentena": ["__GLOBAL_CUARENTENA_INTCOMEX__"],
}

CONSUMER_CAPPED = {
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

BOUTIQUES = [
    "bazar-viamx-nfl.gdl",
    "cigarros-bazar",
    "dulces-bazar",
    "kiosco-digital",
    "mi-puesto-bazar",
    "ofertas-y-liquidaciones",
]


def _md5_file(path: str) -> str:
    h = hashlib.md5()
    with open(path, "rb") as f:
        while chunk := f.read(65536):
            h.update(chunk)
    return h.hexdigest()


def _load_json(path: str) -> Any:
    with open(path, "r", encoding="utf-8-sig") as f:
        return json.load(f)


def audit_domain_agent(
    agent_id: str,
    compact: List[Dict[str, Any]],
    manifest: Dict[str, Any],
    showcase_slices: Dict[str, List[Dict[str, Any]]],
    buscador_by_sku: Dict[str, Dict[str, Any]],
) -> Dict[str, Any]:
    depts = AGENT_DOMAINS[agent_id]
    issues: List[str] = []
    checked_items = 0

    compact_active_by_dept: Dict[str, Dict[str, Dict[str, Any]]] = {d: {} for d in depts}
    for it in compact:
        c = it.get("c")
        if c in compact_active_by_dept and it.get("a", 0) == 0 and int(it.get("stk", 0) or 0) > 0:
            compact_active_by_dept[c][it["s"]] = it

    depts_meta = manifest.get("departments", {})

    for did in depts:
        if did not in depts_meta:
            issues.append(f"[{did}] Ausente en departments_manifest.json")
            continue
        meta = depts_meta[did]
        part_items: List[Dict[str, Any]] = []
        for pname in meta.get("parts", []):
            p1 = os.path.join(PCC_DATA_DIR, "departments", pname)
            p2 = os.path.join(ROOT_DATA_DIR, "departments", pname)
            if not os.path.exists(p1):
                issues.append(f"[{did}] Falta particion pc-custom-lab: {pname}")
                continue
            if not os.path.exists(p2):
                issues.append(f"[{did}] Falta particion data/: {pname}")
            elif _md5_file(p1) != _md5_file(p2):
                issues.append(f"[{did}] MD5 distinto entre pc-custom-lab y data/: {pname}")
            part_items.extend(_load_json(p1))

        if len(part_items) != meta.get("count"):
            issues.append(f"[{did}] Conteo manifiesto ({meta.get('count')}) != particiones ({len(part_items)})")
        if len(part_items) != len(compact_active_by_dept[did]):
            issues.append(f"[{did}] Particiones ({len(part_items)}) != compact activos ({len(compact_active_by_dept[did])})")

        # Auditar vitrina showcase del departamento
        for sit in showcase_slices.get(did, []):
            sku = sit.get("s", "")
            if sku not in compact_active_by_dept[did]:
                issues.append(f"[{did}] Fuga en showcase ct-showcase-data.js: {sku}")

        for it in part_items:
            checked_items += 1
            sku = it.get("s", "")
            prov = it.get("prov", "")
            title = it.get("n", "")
            desc = it.get("d", "")
            p = float(it.get("p", 0) or 0)
            o = float(it.get("o", 0) or 0)
            du = f"{title} {desc}".upper()

            if it.get("c") != did:
                issues.append(f"[{did}] SKU {sku} mezclado con categoria c={it.get('c')}")
            if it.get("a", 0) != 0 or int(it.get("stk", 0) or 0) <= 0:
                issues.append(f"[{did}] Fuga cuarentena/agotado en particion: {sku}")
            if prov in ("A", "B") and (" " in sku or not any(ch.isdigit() for ch in sku)):
                issues.append(f"[{did}] SKU invalido tipo leyenda: {sku}")
            if p <= 0 or o < p:
                issues.append(f"[{did}] Precio inconsistente {sku}: p={p}, o={o}")
            if prov == "B" and (p >= 900000 or p < 7.5):
                issues.append(f"[{did}] Sentinel Intcomex activo en {sku}: p={p}")

            if len(title.strip()) < 6 or "\ufffd" in title or title.endswith("..."):
                issues.append(f"[{did}] Titulo defectuoso en {sku}: {title!r}")
            if "Precio en pesos mexicanos (MXN)" not in desc:
                issues.append(f"[{did}] Sin leyenda legal en {sku}")

            # Reglas estrictas anti-mezcla memorias y audio
            if did.startswith("memorias_ram"):
                if any(k in du for k in ("PENDRIVE", "DATATRAVELER", "FLASH DRIVE", "IRONKEY", "MICROSD", "SDHC", "SDXC")):
                    issues.append(f"[{did}] USB/MicroSD mezclado en RAM: {sku}")
                if not any(k in du for k in ("DDR", "DIMM", "SODIMM", "UDIMM", "RDIMM", "ECC", "MEMORY", "MEMORIA", "TRUDDR")):
                    issues.append(f"[{did}] RAM sin marcador DDR/DIMM: {sku}")
            elif did == "memorias_usb_pendrives":
                if any(k in du for k in ("DDR3", "DDR4", "DDR5", "SODIMM", "UDIMM", "RDIMM")):
                    issues.append(f"[{did}] RAM DDR mezclada en USB Pendrives: {sku}")
            elif did == "tarjetas_microsd":
                if any(k in du for k in ("DDR3", "DDR4", "DDR5", "PENDRIVE")):
                    issues.append(f"[{did}] RAM/USB mezclado en MicroSD: {sku}")
            elif did == "bocinas_sonido":
                tu = title.upper()
                if any(k in tu for k in ("HEADPHONE", "AUDIFONO", "AUDÍFONO", "EARPHONE", "HEADSET")) and not any(ok in tu for ok in ("JBL CLIP 4", "ENTRADA DE AUDIFONOS", "BOM JAM SPEAKER")):
                    issues.append(f"[{did}] Audifonos mezclados en bocinas: {sku} ({title[:50]})")
            elif did == "ofimatica_productividad":
                tu = title.upper()
                if any(k in tu for k in ("CABLE HDMI", "PATCH CORD", "CAMARA", "CÁMARA", "DVR ", "NVR ", "PROVISION ISR")):
                    issues.append(f"[{did}] Hardware o CCTV mezclado en ofimatica: {sku} ({title[:50]})")

            b_item = buscador_by_sku.get(sku)
            if not b_item:
                issues.append(f"[{did}] Activo faltante en buscador: {sku}")
            elif abs(float(b_item.get("p", 0)) - p) > 0.05:
                issues.append(f"[{did}] Precio desfasado en buscador {sku}: bus={b_item.get('p')} vs cat={p}")

    return {
        "agent": agent_id,
        "status": "PASS" if not issues else "FAIL",
        "departments": len(depts),
        "checked_items": checked_items,
        "issues_count": len(issues),
        "issues": issues[:25],
    }


def audit_global_agent18(compact: List[Dict[str, Any]], manifest: Dict[str, Any]) -> Dict[str, Any]:
    issues: List[str] = []
    pcc_compact = os.path.join(PCC_DATA_DIR, "catalogo_maestro_compact.json")
    root_compact = os.path.join(ROOT_DATA_DIR, "catalogo_maestro_compact.json")
    if not os.path.exists(root_compact) or _md5_file(pcc_compact) != _md5_file(root_compact):
        issues.append("Desfase MD5 de catalogo_maestro_compact.json entre pc-custom-lab/data y data/")

    if len(compact) < 18000:
        issues.append(f"Posible borrado masivo de registros/cuarentena: total={len(compact)}")

    depts_keys = set(manifest.get("departments", {}).keys())
    if depts_keys != DEPT_ID_SET:
        issues.append(f"Manifiesto != 67 departamentos canonicos: diff={depts_keys ^ DEPT_ID_SET}")

    # Cero archivos JSON huerfanos en departments/
    expected_parts = {p for m in manifest.get("departments", {}).values() for p in m.get("parts", [])}
    for sub in (PCC_DATA_DIR, ROOT_DATA_DIR):
        ddir = os.path.join(sub, "departments")
        actual = {os.path.basename(f) for f in glob.glob(os.path.join(ddir, "*.json"))}
        extra = actual - expected_parts
        if extra:
            issues.append(f"Archivos huerfanos en {ddir}: {sorted(extra)[:10]}")

    # Verificar cuarentena intacta con stock=0 y fotos preservadas
    quarantined = [x for x in compact if x.get("a", 0) == 1]
    missing_img = 0
    bad_q_stk = 0
    for q in quarantined:
        if int(q.get("stk", 0) or 0) != 0:
            bad_q_stk += 1
        k = q.get("k") or []
        if k and not os.path.exists(os.path.join(BASE_DIR, "pc-custom-lab", k[0])):
            missing_img += 1
    if bad_q_stk:
        issues.append(f"Articulos en cuarentena con stk > 0: {bad_q_stk}")
    if missing_img > 50:
        issues.append(f"Fotos faltantes de articulos en cuarentena: {missing_img}")

    # Verificar integridad i=1 real (ninguno <= 500B o inexistente)
    false_i1 = 0
    for it in compact:
        if it.get("i", 0) == 1 and it.get("prov") in ("A", "B"):
            k = it.get("k") or []
            fp = os.path.join(BASE_DIR, "pc-custom-lab", k[0]) if k else ""
            if not fp or not os.path.exists(fp) or os.path.getsize(fp) <= 500:
                false_i1 += 1
    if false_i1:
        issues.append(f"Articulos marcados i=1 sin WebP valido en disco: {false_i1}")

    # Paridad compartida en data/ vs pc-custom-lab/data/
    for fname in ("inventario_maestro_buscador.json", "hardware_ensamble.json", "liquidaciones_outlet.json", "departments_manifest.json", "ct-showcase-data.js"):
        f1 = os.path.join(PCC_DATA_DIR, fname)
        f2 = os.path.join(ROOT_DATA_DIR, fname)
        if not os.path.exists(f1) or not os.path.exists(f2) or _md5_file(f1) != _md5_file(f2):
            issues.append(f"Desfase MD5 entre pc-custom-lab/data y data/ para {fname}")

    # Auditar las 6 boutiques: aparador JSON + HTML boutiqueProducts (fidelidad exacta vs catalogo/Excel)
    q_skus = {x["s"] for x in quarantined}
    active_map = {x["s"]: x for x in compact if x.get("a", 0) == 0}
    for store in BOUTIQUES:
        ap_path = os.path.join(BASE_DIR, store, "data", "catalogo_aparador_200.json")
        if not os.path.exists(ap_path):
            issues.append(f"Falta catalogo_aparador_200.json en {store}")
            continue
        ap = _load_json(ap_path)
        for row in ap:
            s = row.get("sku") or row.get("s") or ""
            p = float(row.get("p") or row.get("precio") or 0)
            if s in q_skus:
                issues.append(f"Boutique {store} contiene SKU en cuarentena: {s}")
                break
            if p <= 0 or (str(s).startswith("B-") and p >= 900000):
                issues.append(f"Boutique {store} precio invalido/sentinel {s}: p={p}")
                break
            if s in active_map and abs(p - float(active_map[s]["p"])) > 0.02:
                issues.append(f"Boutique {store} precio desfasado vs Excel/catalogo {s}: {p} != {active_map[s]['p']}")
                break
        idx_html = os.path.join(BASE_DIR, store, "index.html")
        if os.path.exists(idx_html):
            txt = open(idx_html, "r", encoding="utf-8-sig").read()
            m = re.search(r"const\s+(?:boutiqueProducts|defaultAparador200)\s*=\s*(\[.*?\]);", txt)
            if m:
                arr = json.loads(m.group(1))
                for row in arr:
                    s = row.get("sku", "")
                    p = float(row.get("p") or 0)
                    if s in q_skus or (s in active_map and abs(p - float(active_map[s]["p"])) > 0.02):
                        issues.append(f"HTML {store}/index.html aparador desincronizado vs Excel en {s}: {p} != {active_map.get(s,{}).get('p')}")
                        break

    # Verificar que todos los activos CT coincidan exactamente con Excel distribuidor
    ct_fn = _find_latest_ct_file("LISTA DE PRECIOS DE CT")
    if ct_fn:
        excel_p: Dict[str, float] = {}
        sheets = read_xlsx_workbook(os.path.join(PCC_DATA_DIR, ct_fn))
        for sname, rows in sheets.items():
            if sname in ("LISTA DE PRECIOS", "INDICE", "DIRECTORIO", "DIRECTORIO DE COORDINADORES"):
                continue
            pcol = "J"
            for _, cells in rows:
                f = str(cells.get("F", "")).strip()
                if f.upper() == "CLAVE":
                    if str(cells.get("I", "")).strip().upper() == "PRECIO":
                        pcol = "I"
                    elif str(cells.get("J", "")).strip().upper() == "PRECIO":
                        pcol = "J"
                    continue
                if not f or f.upper() in ("CLAVE", "NAN") or " " in f or not any(ch.isdigit() for ch in f):
                    continue
                try:
                    pval = float(str(cells.get(pcol, "")).replace(",", "").replace("$", "").strip())
                except ValueError:
                    continue
                if pval <= 0:
                    continue
                h = str(cells.get("H", "")).strip().lower()
                costo = pval if h == "m" else pval * TIPO_CAMBIO
                sku_f = "A-" + clean_sku(f)
                if sku_f not in excel_p:
                    excel_p[sku_f] = round(costo * MARGEN_OFERTA, 2)
        for s, exp_p in excel_p.items():
            live = active_map.get(s)
            if not live:
                issues.append(f"SKU valido en Excel faltante o en cuarentena indebida: {s} (${exp_p:,.2f})")
                break
            if abs(float(live["p"]) - exp_p) > 0.02:
                issues.append(f"Desfase precio vs Excel para {s}: publicado={live['p']} vs Excel={exp_p}")
                break

    # Verificar que las 8 PCs VECTEC coincidan exactamente con suma de componentes Excel x 2.20
    spec_path = os.path.join(PCC_DATA_DIR, "vectec_builds_spec.json")
    if os.path.exists(spec_path):
        for b in _load_json(spec_path):
            s = b["sku_ensamble"]
            expected = round(float(b["precio_publico_total"]), 2)
            live = active_map.get(s)
            if not live or abs(float(live["p"]) - expected) > 0.05:
                issues.append(f"Ensamble {s} desfasado vs x2.20 componentes: {live.get('p') if live else 'N/A'} != {expected}")

    return {
        "agent": "18-cruce-intcomex-y-cuarentena",
        "status": "PASS" if not issues else "FAIL",
        "departments": 67,
        "checked_items": len(compact),
        "quarantined_total": len(quarantined),
        "issues_count": len(issues),
        "issues": issues[:25],
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--departamento", default="all", help="Nombre de agente o 'all'")
    args = parser.parse_args()

    compact = _load_json(os.path.join(PCC_DATA_DIR, "catalogo_maestro_compact.json"))
    manifest = _load_json(os.path.join(PCC_DATA_DIR, "departments_manifest.json"))
    buscador = _load_json(os.path.join(PCC_DATA_DIR, "inventario_maestro_buscador.json"))
    buscador_by_sku = {x["sku"]: x for x in buscador if x.get("sku")}

    showcase_js = open(os.path.join(PCC_DATA_DIR, "ct-showcase-data.js"), "r", encoding="utf-8-sig").read()
    m_sc = re.search(r"window\.CT_SHOWCASE_SLICES\s*=\s*(\{.*\});", showcase_js, re.S)
    showcase_slices = json.loads(m_sc.group(1)) if m_sc else {}

    targets = list(AGENT_DOMAINS.keys()) if args.departamento == "all" else [args.departamento]
    results: List[Dict[str, Any]] = []
    failed = 0

    for ag in targets:
        if ag not in AGENT_DOMAINS:
            print(f"[ERROR] Agente desconocido: {ag}")
            return 2
        if ag == "18-cruce-intcomex-y-cuarentena":
            res = audit_global_agent18(compact, manifest)
        else:
            res = audit_domain_agent(ag, compact, manifest, showcase_slices, buscador_by_sku)
        results.append(res)
        if res["status"] != "PASS":
            failed += 1
        print(f"  [{res['status']}] {ag:32s} | items={res['checked_items']:6,} | issues={res['issues_count']}")
        for iss in res["issues"][:5]:
            print(f"      ! {iss}")

    out_path = os.path.join(PCC_DATA_DIR, "reporte_18_agentes.json")
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump({"failed_agents": failed, "agents": results}, f, indent=2, ensure_ascii=False)

    print(f"\n[18 Agentes] Completados: {len(results)} | PASS: {len(results)-failed} | FAIL: {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
