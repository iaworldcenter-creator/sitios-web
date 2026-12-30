#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
VECTEC - Verificador de Paridad de los 8 Sitios Web
Valida sincronizacion exacta (MD5) de catalogos JSON, JS compartidos (incluyendo
fallback A- en shared-drawers-vectec.js y worker endpoint en shared-cart-whatsapp.js)
y paridad de precios/cuarentena en los 6 aparadores boutique (JSON + HTML inline).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from typing import Dict, List

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PCC_DIR = os.path.join(BASE_DIR, "pc-custom-lab")
PCC_DATA_DIR = os.path.join(PCC_DIR, "data")

REPOS_ESPEJO = [
    "pc-custom-lab",
    "bazar-viamx-nfl.gdl",
    "cigarros-bazar",
    "dulces-bazar",
    "kiosco-digital",
    "mi-puesto-bazar",
    "ofertas-y-liquidaciones",
    "VECTEC",
]

BOUTIQUES = [
    "bazar-viamx-nfl.gdl",
    "cigarros-bazar",
    "dulces-bazar",
    "kiosco-digital",
    "mi-puesto-bazar",
    "ofertas-y-liquidaciones",
]


def _md5(path: str) -> str:
    h = hashlib.md5()
    with open(path, "rb") as f:
        while ch := f.read(65536):
            h.update(ch)
    return h.hexdigest()


def sincronizar_aparadores() -> int:
    """Importa helper maestro cuando se requiere regenerar escaparates."""
    from scripts.actualizar_catalogo_maestro import sync_boutiques_aparador
    compact = json.load(open(os.path.join(PCC_DATA_DIR, "catalogo_maestro_compact.json"), "r", encoding="utf-8-sig"))
    active = [x for x in compact if x.get("a", 0) == 0 and int(x.get("stk", 0) or 0) > 0]
    res = sync_boutiques_aparador(active)
    print("[Paridad] Aparadores sincronizados:", res)
    return 0


def auditar_paridad(post_deploy: bool = False) -> int:
    issues: List[str] = []
    compact = json.load(open(os.path.join(PCC_DATA_DIR, "catalogo_maestro_compact.json"), "r", encoding="utf-8-sig"))
    active_by_sku = {x["s"]: x for x in compact if x.get("a", 0) == 0}
    quar_skus = {x["s"] for x in compact if x.get("a", 0) == 1}

    # 1. Paridad boutique JSON + HTML
    for st in BOUTIQUES:
        ap_path = os.path.join(BASE_DIR, st, "data", "catalogo_aparador_200.json")
        if not os.path.exists(ap_path):
            issues.append(f"[{st}] Falta data/catalogo_aparador_200.json")
            continue
        ap = json.load(open(ap_path, "r", encoding="utf-8-sig"))
        ab = [x for x in ap if str(x.get("sku", "")).startswith(("A-", "B-"))]
        if len(ab) != 200:
            issues.append(f"[{st}] aparador AB count={len(ab)} != 200")
        for x in ab:
            s = x["sku"]
            p = float(x.get("p") or x.get("precio") or 0)
            if s in quar_skus:
                issues.append(f"[{st}] SKU en cuarentena presente en aparador JSON: {s}")
            elif s not in active_by_sku:
                issues.append(f"[{st}] SKU ausente en catalogo activo: {s}")
            elif abs(p - float(active_by_sku[s]["p"])) > 0.05:
                issues.append(f"[{st}] Desfase precio JSON {s}: {p} != {active_by_sku[s]['p']}")

        idx_html = os.path.join(BASE_DIR, st, "index.html")
        if os.path.exists(idx_html):
            txt = open(idx_html, "r", encoding="utf-8-sig").read()
            m = re.search(r"const\s+(?:boutiqueProducts|defaultAparador200)\s*=\s*(\[.*?\]);", txt)
            if m:
                arr = json.loads(m.group(1))
                for x in arr:
                    s = x.get("sku", "")
                    p = float(x.get("p") or 0)
                    if s in quar_skus or s not in active_by_sku or abs(p - float(active_by_sku[s]["p"])) > 0.02:
                        issues.append(f"[{st}] index.html aparador desfasado en {s} (p={p})")
                        break

    # 2. Contrato Runtime JS/Manifest de Vitrinas + Higiene URLs en todos los repos
    manifest_path = os.path.join(PCC_DATA_DIR, "departments_manifest.json")
    if not os.path.exists(manifest_path):
        issues.append("[pc-custom-lab] Falta data/departments_manifest.json")
    else:
        mf = json.load(open(manifest_path, "r", encoding="utf-8-sig"))
        depts_mf = mf.get("departments", {})
        if len(depts_mf) < 60:
            issues.append(f"[manifest] Solo {len(depts_mf)} departamentos en departments_manifest.json")
        for did, meta in depts_mf.items():
            cnt = int(meta.get("count", 0))
            files_list = meta.get("files") or []
            if cnt > 0 and not files_list:
                issues.append(f"[manifest] Departamento {did} ({cnt} items) sin propiedad 'files' (crashea catalog-worker.js)")
            for relp in files_list:
                fpath = os.path.join(PCC_DIR, relp)
                if not os.path.exists(fpath):
                    issues.append(f"[manifest] Archivo particion faltante: pc-custom-lab/{relp}")

    showcase_path = os.path.join(PCC_DIR, "js", "ct-showcase-data.js")
    if not os.path.exists(showcase_path):
        issues.append("[pc-custom-lab] Falta js/ct-showcase-data.js")
    else:
        sc_txt = open(showcase_path, "r", encoding="utf-8-sig").read()
        for required_sym in ("window.PC_DEPARTAMENTOS", "window.PC_SUBDEPARTAMENTOS", "window.CT_CATALOG_DATA_INITIAL"):
            if required_sym not in sc_txt:
                issues.append(f"[ct-showcase-data.js] Falta exportacion critica {required_sym} (vitrinas quedarian vacias)")
        m_init = re.search(r"window\.CT_CATALOG_DATA_INITIAL\s*=\s*(\[.*?\]);", sc_txt, re.S)
        if m_init:
            try:
                init_arr = json.loads(m_init.group(1))
                seen_skus = set()
                dup_skus = []
                for it in init_arr:
                    sk = it.get("s") or it.get("sku")
                    if sk in seen_skus:
                        dup_skus.append(sk)
                    seen_skus.add(sk)
                if len(init_arr) < 100:
                    issues.append(f"[ct-showcase-data.js] CT_CATALOG_DATA_INITIAL insuficiente: {len(init_arr)} items")
                if dup_skus:
                    issues.append(f"[ct-showcase-data.js] {len(dup_skus)} SKUs duplicados en vitrinas iniciales: {dup_skus[:5]}")
            except Exception as ex:
                issues.append(f"[ct-showcase-data.js] JSON invalido en CT_CATALOG_DATA_INITIAL: {ex}")

    # Higiene de URLs case-sensitive /VECTEC/, assets rotos y etiquetas prohibidas en paginas vivas
    import subprocess
    for js_chk in (
        os.path.join(PCC_DIR, "js", "catalog-worker.js"),
        os.path.join(PCC_DIR, "js", "ct-exact-catalog-engine.js"),
        os.path.join(PCC_DIR, "js", "ct-showcase-data.js"),
        os.path.join(BASE_DIR, "js", "shared-instant-search.js"),
        os.path.join(BASE_DIR, "js", "shared-product-modal.js"),
        os.path.join(BASE_DIR, "js", "shared-drawers-vectec.js"),
    ):
        if os.path.exists(js_chk):
            res = subprocess.run(["node", "--check", js_chk], capture_output=True, text=True)
            if res.returncode != 0:
                issues.append(f"[node --check] Error sintactico en {os.path.relpath(js_chk, BASE_DIR)}: {res.stderr.strip()}")

    for repo_chk in ["."] + [r for r in REPOS_ESPEJO if r != "VECTEC"]:
        for fn in ("index.html", "producto.html", "checkout.html"):
            fp = os.path.join(BASE_DIR, repo_chk, fn)
            if not os.path.exists(fp):
                continue
            htxt = open(fp, "r", encoding="utf-8-sig").read()
            if "iaworldcenter-creator.github.io/VECTEC/" in htxt:
                issues.append(f"[{repo_chk}/{fn}] URL mayuscula /VECTEC/ detectada (GitHub Pages 404)")
            if "**Envío Gratis**" in htxt or "(+25%)" in htxt:
                issues.append(f"[{repo_chk}/{fn}] Texto de markdown **Envío Gratis** o (+25%) visible en UI")
            if "ecosystem-catalog-engine.js" in htxt:
                issues.append(f"[{repo_chk}/{fn}] Referencia rota 404 a ecosystem-catalog-engine.js")

    # 3. Paridad de JS criticos y JSONs maestros en todos los repos cuando post_deploy=True
    if post_deploy:
        shared_js = ["shared-drawers-vectec.js", "shared-cart-whatsapp.js", "shared-instant-search.js", "shared-product-modal.js"]
        for js_fn in shared_js:
            src_js = os.path.join(BASE_DIR, "js", js_fn)
            if not os.path.exists(src_js):
                continue
            src_h = _md5(src_js)
            for repo in REPOS_ESPEJO:
                dst_js = os.path.join(BASE_DIR, repo, "js", js_fn)
                if not os.path.exists(dst_js) or _md5(dst_js) != src_h:
                    issues.append(f"[{repo}] JS desincronizado: js/{js_fn}")

        core_data = ["catalogo_maestro_compact.json", "inventario_maestro_buscador.json", "departments_manifest.json", "hardware_ensamble.json", "liquidaciones_outlet.json", "ct-showcase-data.js"]
        for df in core_data:
            src_d = os.path.join(PCC_DATA_DIR, df)
            src_h = _md5(src_d)
            for repo in ["VECTEC"] + BOUTIQUES:
                dst_d = os.path.join(BASE_DIR, repo, "data", df)
                if not os.path.exists(dst_d) or _md5(dst_d) != src_h:
                    issues.append(f"[{repo}] Data desincronizado: data/{df}")
            root_d = os.path.join(BASE_DIR, "data", df)
            if not os.path.exists(root_d) or _md5(root_d) != src_h:
                issues.append(f"[sitios-web raiz] Data desincronizado: data/{df}")

    out_path = os.path.join(PCC_DATA_DIR, "reporte_paridad_ocho_sitios.json")
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump({"post_deploy": post_deploy, "issues_count": len(issues), "issues": issues}, f, indent=2, ensure_ascii=False)

    print(f"[Paridad 8 Sitios] (post_deploy={post_deploy}) Issues: {len(issues)}")
    for iss in issues[:25]:
        print("  !", iss)
    return 1 if issues else 0


if __name__ == "__main__":
    post = "--post-deploy" in sys.argv
    raise SystemExit(auditar_paridad(post_deploy=post))
