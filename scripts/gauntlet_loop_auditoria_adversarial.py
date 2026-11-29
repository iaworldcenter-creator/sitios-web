#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
VECTEC - Supervisor Adversarial Bloqueante (Gauntlet Final)
Ejecuta los 18 agentes especializados de dominio + auditoria sintactica/funcional JS
+ deteccion de anomalias extremas, colisiones USB/RAM/SD y cuarentena intacta.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from collections import Counter
from datetime import datetime
from typing import Any, Dict, List

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS_DIR = os.path.join(BASE_DIR, "scripts")
PCC_DATA_DIR = os.path.join(BASE_DIR, "pc-custom-lab", "data")

for p in (BASE_DIR, SCRIPTS_DIR):
    if p not in sys.path:
        sys.path.insert(0, p)

from scripts.sincronizar_fuente_datos import clean_sku, clean_text
from scripts.clasificador_semantico_vectec import clasificar_producto_semantico
from scripts.regenerar_vitrinas_congruentes import regenerar_vitrinas_congruentes
import scripts.agente_clasificador_remoto as acr


# Mantiene helpers compatibles para importaciones heredadas
def infer_brand(desc: str, sku: str) -> str:
    return "VECTEC"


def extract_tdp(desc: str) -> str:
    m = re.search(r"(\d{2,3})\s*W\b", desc.upper())
    return m.group(1) if m else "65"


def extract_socket_robusto(desc: str) -> str:
    du = desc.upper()
    for pat in ("LGA1851", "LGA1700", "LGA1200", "AM5", "AM4"):
        if pat in du:
            return pat
    return "MULTI"


def extract_ram_type_robusto(desc: str) -> str:
    du = desc.upper()
    return "DDR5" if "DDR5" in du else ("DDR3" if "DDR3" in du else "DDR4")


def ejecutar_arbitro_adversarial() -> Dict[str, Any]:
    compact = acr._load_json(os.path.join(PCC_DATA_DIR, "catalogo_maestro_compact.json"))
    manifest = acr._load_json(os.path.join(PCC_DATA_DIR, "departments_manifest.json"))
    buscador = acr._load_json(os.path.join(PCC_DATA_DIR, "inventario_maestro_buscador.json"))
    hw = acr._load_json(os.path.join(PCC_DATA_DIR, "hardware_ensamble.json"))
    buscador_by_sku = {x["sku"]: x for x in buscador if x.get("sku")}

    sc_txt = open(os.path.join(PCC_DATA_DIR, "ct-showcase-data.js"), "r", encoding="utf-8-sig").read()
    m_sc = re.search(r"window\.CT_SHOWCASE_SLICES\s*=\s*(\{.*\});", sc_txt, re.S)
    showcase_slices = json.loads(m_sc.group(1)) if m_sc else {}

    agent_reports: List[Dict[str, Any]] = []
    blocking_errors: List[str] = []

    for ag in acr.AGENT_DOMAINS:
        if ag == "18-cruce-intcomex-y-cuarentena":
            r = acr.audit_global_agent18(compact, manifest)
        else:
            r = acr.audit_domain_agent(ag, compact, manifest, showcase_slices, buscador_by_sku)
        agent_reports.append(r)
        if r["status"] != "PASS":
            blocking_errors.extend(f"[{ag}] {iss}" for iss in r["issues"])

    # Validacion adicional de configuraciones turnkey 1322 en hardware_ensamble y buscador
    cfg_rows = hw.get("configuraciones_armadas", [])
    if len(cfg_rows) != 12:
        blocking_errors.append(f"Se esperaban 12 configuraciones turnkey en hardware_ensamble.json, hay {len(cfg_rows)}")
    for cfg in cfg_rows:
        sku = cfg.get("sku", "")
        p = float(cfg.get("precio", 0) or 0)
        if p <= 5000 or p > 120000:
            blocking_errors.append(f"Configuracion turnkey fuera de rango {sku}: p={p}")
        if sku not in buscador_by_sku:
            blocking_errors.append(f"Configuracion turnkey ausente en buscador: {sku}")

    # Validar sintaxis JS de shared-drawers-vectec.js si node esta disponible
    node_bin = shutil.which("node")
    shared_drawers = os.path.join(BASE_DIR, "js", "shared-drawers-vectec.js")
    if node_bin and os.path.exists(shared_drawers):
        chk = subprocess.run([node_bin, "--check", shared_drawers], capture_output=True, text=True)
        if chk.returncode != 0:
            blocking_errors.append(f"Error de sintaxis en js/shared-drawers-vectec.js: {chk.stderr.strip()}")
        drw_txt = open(shared_drawers, "r", encoding="utf-8-sig").read()
        if "vectec/assets/img/${sku}.webp" in drw_txt:
            blocking_errors.append("js/shared-drawers-vectec.js aun usa fallback ${sku}.webp sin remover prefijo A-")

    active_cnt = sum(1 for x in compact if x.get("a", 0) == 0 and int(x.get("stk", 0) or 0) > 0)
    quar_cnt = sum(1 for x in compact if x.get("a", 0) == 1)

    report = {
        "timestamp": datetime.now().isoformat(),
        "status": "PASS" if not blocking_errors else "FAIL",
        "total_compact": len(compact),
        "total_active": active_cnt,
        "total_quarantined": quar_cnt,
        "agents_passed": sum(1 for r in agent_reports if r["status"] == "PASS"),
        "agents_total": len(agent_reports),
        "blocking_errors_count": len(blocking_errors),
        "blocking_errors": blocking_errors[:50],
        "agent_reports": agent_reports,
    }
    return report


def main() -> int:
    print("=================================================================")
    print("  SUPERVISOR ADVERSARIAL FINAL VECTEC (18 AGENTES + GAUNTLET)    ")
    print("=================================================================")
    rep = ejecutar_arbitro_adversarial()
    for r in rep["agent_reports"]:
        print(f"  [{r['status']}] {r['agent']:32s} | items={r['checked_items']:6,} | issues={r['issues_count']}")

    out_path = os.path.join(PCC_DATA_DIR, "auditoria_adversarial_1322_resultado.json")
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(rep, f, indent=2, ensure_ascii=False)

    print("-----------------------------------------------------------------")
    print(f"  Total: {rep['total_compact']:,} | Activos: {rep['total_active']:,} | Cuarentena: {rep['total_quarantined']:,}")
    print(f"  Agentes PASS: {rep['agents_passed']}/{rep['agents_total']} | Errores bloqueantes: {rep['blocking_errors_count']}")
    if rep["blocking_errors"]:
        print("\n[BLOCKED] Errores detectados:")
        for e in rep["blocking_errors"][:20]:
            print("  -", e)
        return 1
    print("[EXITO] Gauntlet adversarial superado al 100% sin errores bloqueantes.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
