from __future__ import annotations

import json
import re
import tempfile
import pandas as pd
import streamlit as st

st.set_page_config(page_title="Kadıköy Kat Karşılığı Teklif Motoru", layout="wide")

st.title("Kadıköy Kentsel Dönüşüm — Kat Karşılığı Teklif Motoru")
st.caption("1. Aşama: İmar & Paylaşım Oranı  |  2. Aşama: Eski Envanter & Yeni Bina Kat Şeması  |  Çıkma yok (Yeni Yönetmelik)")

# ---------- Yardımcılar ----------
def tr_norm(s: str) -> str:
    s = (s or "").strip().lower()
    for a, b in {"ı": "i", "ş": "s", "ğ": "g", "ü": "u", "ö": "o", "ç": "c"}.items():
        s = s.replace(a, b)
    return s

def to_float(x, default=0.0) -> float:
    if x is None or x == "":
        return default
    try:
        if isinstance(x, (int, float)):
            return float(x)
        return float(str(x).replace(".", "").replace(",", ".")) if ("," in str(x) and "." in str(x)) else float(str(x).replace(",", "."))
    except Exception:
        return default

def to_int(x, default=0) -> int:
    try:
        return int(float(str(x).replace(",", ".")))
    except Exception:
        return default

# ---------- Bölge Kuralları ----------
REGIONS = {
    "sahil_prestij": {
        "name": "Sahil / Prestij Aks (Bağdat Cad., Caddebostan, Suadiye, Fenerbahçe)",
        "malik_default": 0.60, "min": 0.55, "max": 0.65, "aktif": True
    },
    "ic_kesim": {
        "name": "İç Kesim (Göztepe, Erenköy, Bostancı, Koşuyolu, Acıbadem)",
        "malik_default": 0.57, "min": 0.52, "max": 0.62, "aktif": True
    },
    "genel_kadikoy": {
        "name": "Genel Kadıköy (Fallback)",
        "malik_default": 0.55, "min": 0.50, "max": 0.60, "aktif": True
    },
    "fikirtepe": {
        "name": "Fikirtepe (Bu sürümde devre dışı)",
        "malik_default": 0.50, "min": 0.50, "max": 0.50, "aktif": False
    },
}

MAHALLE_REGION = {
    "caddebostan": "sahil_prestij", "fenerbahce": "sahil_prestij", "suadiye": "sahil_prestij",
    "goztepe": "ic_kesim", "erenkoy": "ic_kesim", "bostanci": "ic_kesim",
    "kosuyolu": "ic_kesim", "acibadem": "ic_kesim", "hasanpasa": "ic_kesim",
    "osmanaga": "ic_kesim", "rasimpasa": "ic_kesim", "caferaga": "ic_kesim",
    "zuhtupasa": "ic_kesim", "kiziltoprak": "ic_kesim", "sahrayicedit": "ic_kesim",
    "merdivenkoy": "ic_kesim", "dumlupinar": "ic_kesim", "fikirtepe": "fikirtepe",
}

def propose_region(mahalle: str) -> str:
    return MAHALLE_REGION.get(tr_norm(mahalle), "genel_kadikoy")

# ---------- PDF Okuma ----------
def read_pdf_text(path: str) -> str:
    try:
        import pdfplumber
        with pdfplumber.open(path) as pdf:
            return "\n".join((p.extract_text() or "") for p in pdf.pages)
    except Exception:
        return ""

def extract_pdf_fields(text: str) -> dict:
    out = {}
    patterns = {
        "ada": r"(?i)\bAda\b\s*[:\-]?\s*(\d+)",
        "parsel": r"(?i)\bParsel\b\s*[:\-]?\s*(\d+)",
        "parsel_alan_m2": r"(?i)\bParsel\s+Alan[ıi]\b\s*[:\-]?\s*([0-9]+(?:[.,][0-9]+)?)",
        "taks": r"(?i)\bTAKS\b\s*[:\-]?\s*([0-9]+(?:[.,][0-9]+)?)",
        "kaks": r"(?i)\b(?:KAKS|Emsal)\b\s*[:\-]?\s*([0-9]+(?:[.,][0-9]+)?)",
        "yencok": r"(?i)\bYen[çc]ok\b\s*[:\-]?\s*([0-9]+(?:[.,][0-9]+)?)",
        "kat_adedi": r"(?i)\bKat\s+Adedi\b\s*[:\-]?\s*(\d+)",
    }
    for k, pat in patterns.items():
        m = re.search(pat, text or "")
        if m:
            out[k] = m.group(1)
    return out

# ---------- Session State ----------
if "stage1" not in st.session_state:
    st.session_state.stage1 = {
        "ilce": "Kadıköy", "mahalle": "", "ada": "", "parsel": "",
        "parsel_alan": 1000.0, "taks": 0.35, "kaks": 2.07, "yencok": 30.0,
        "kat_adedi": 10, "ortak_alan": 45.0,
        "region_key": "genel_kadikoy", "malik_payi": 0.55, "approved": False
    }

if "units_df" not in st.session_state:
    st.session_state.units_df = pd.DataFrame([
        {"ID": "B1", "Malik": "Ayşe Yılmaz", "Cins": "Mesken", "Kat": 2, "Eski m²": 100.0, "Cephe": "Ön"},
        {"ID": "B2", "Malik": "Mehmet Demir", "Cins": "Mesken", "Kat": 3, "Eski m²": 100.0, "Cephe": "Arka"},
        {"ID": "B3", "Malik": "Ayşe Yılmaz", "Cins": "Mesken", "Kat": 4, "Eski m²": 100.0, "Cephe": "Ön"},
        {"ID": "B4", "Malik": "Kafe Ltd.", "Cins": "Dükkan", "Kat": 0, "Eski m²": 50.0, "Cephe": "Cadde"},
        {"ID": "B5", "Malik": "Ali Veli", "Cins": "Dubleks", "Kat": 10, "Eski m²": 200.0, "Cephe": "Ön"},
    ])

if "slots_df" not in st.session_state:
    st.session_state.slots_df = pd.DataFrame()

# ---------- Yerleşim / Kat Şeması Üretici ----------
def generate_floor_slots(s1: dict, units_df: pd.DataFrame) -> pd.DataFrame:
    kat_adedi = max(1, to_int(s1["kat_adedi"], 10))
    region = REGIONS[s1["region_key"]]
    malik_payi = to_float(s1["malik_payi"], region["malik_default"])

    parsel_alan = to_float(s1["parsel_alan"])
    kaks = to_float(s1["kaks"])
    ortak = to_float(s1["ortak_alan"])

    toplam_emsal = parsel_alan * kaks
    net_emsal = max(0.0, toplam_emsal - ortak)
    malik_havuz = net_emsal * malik_payi
    muteahhit_havuz = net_emsal * (1.0 - malik_payi)

    # Eski birimleri hazırla
    units = units_df.copy()
    units["Eski m²"] = units["Eski m²"].apply(to_float)
    units["Kat"] = units["Kat"].apply(to_int)
    total_eski = units["Eski m²"].sum() or 1.0

    # Malik bazında toplam hak (eski m² oranına göre malik havuzundan pay)
    owner_totals = units.groupby("Malik")["Eski m²"].sum().to_dict()
    owner_eski_kat = units.groupby("Malik")["Kat"].min().to_dict()
    owner_cins = units.groupby("Malik")["Cins"].first().to_dict()

    dukkans = units[units["Cins"].str.lower().str.contains("dükkan|dukkan")]
    dubleksler = units[units["Cins"].str.lower().str.contains("dubleks")]
    meskenler = units[~units.index.isin(dukkans.index) & ~units.index.isin(dubleksler.index)]

    # Kat başına daire sayısı (dükkanlar zemin, üst katlar 2'şer veya 3'er daire)
    slots = []
    # Zemin kat dükkanları
    dukkan_sayisi = max(1, len(dukkans)) if len(dukkans) > 0 else 0
    for i in range(dukkan_sayisi):
        eski_m2 = dukkans.iloc[i]["Eski m²"] if i < len(dukkans) else 60.0
        malik = dukkans.iloc[i]["Malik"] if i < len(dukkans) else "MÜTEAHHİT"
        slots.append({
            "Daire No": f"Z-D{i+1}", "Kat": 0, "Tip": "Dükkan",
            "Cephe": "Cadde", "Sahip": malik, "m²": round(eski_m2 * malik_payi, 1),
            "Not": "Zemin dükkan (korunur)"
        })

    # Üst katlar için slot üretimi (kat başına 2 veya 3 daire)
    ortalama_daire = net_emsal / max(1, len(owner_totals) + 2)
    if ortalama_daire > 140:
        per_floor = 2
    elif ortalama_daire > 90:
        per_floor = 3
    else:
        per_floor = 4

    # Toplam daire ihtiyacı: malik grupları + müteahhit için ~2-3 daire
    hedef_toplam_slot = max(len(owner_totals) + 2, int(net_emsal // 85))
    hedef_kat = max(1, min(kat_adedi, (hedef_toplam_slot + per_floor - 1) // per_floor))

    # Kat listesi oluştur (en üstten aşağıya doğru atama yapacağız)
    floor_slots = []
    for kat in range(hedef_kat, 0, -1):
        for j in range(per_floor):
            cephe = "Ön" if j % 2 == 0 else "Arka"
            floor_slots.append({
                "Daire No": f"K{kat}-D{j+1}",
                "Kat": kat,
                "Tip": "Mesken",
                "Cephe": cephe,
                "Sahip": "",
                "m²": round(net_emsal / max(1, hedef_kat * per_floor), 1),
                "Not": ""
            })

    # Dubleks varsa en üst katı dubleks yap
    if len(dubleksler) > 0:
        ust_slots = [s for s in floor_slots if s["Kat"] == hedef_kat]
        for s in ust_slots:
            s["Tip"] = "Dubleks"

    # Atama: Önce malikler (kat yakınlığına göre), kalan slotlar MÜTEAHHİT (varsayılan üst katlardan başlayarak)
    malik_slots = [s for s in floor_slots]
    # Malikleri eski katlarına en yakın slotlara yerleştir
    owner_list = sorted(owner_totals.keys(), key=lambda o: owner_eski_kat.get(o, 1))
    used_idx = set()

    for owner in owner_list:
        target_kat = owner_eski_kat.get(owner, 1)
        cins = str(owner_cins.get(owner, "Mesken")).lower()
        # Uygun slot ara
        best_idx = None
        for idx, sl in enumerate(malik_slots):
            if idx in used_idx:
                continue
            if "dubleks" in cins and sl["Tip"] != "Dubleks":
                continue
            best_idx = idx
            break
        if best_idx is None:
            for idx in range(len(malik_slots)):
                if idx not in used_idx:
                    best_idx = idx
                    break
        if best_idx is not None:
            used_idx.add(best_idx)
            malik_slots[best_idx]["Sahip"] = owner
            eski_toplam = owner_totals[owner]
            malik_slots[best_idx]["m²"] = round((eski_toplam / total_eski) * malik_havuz, 1)
            malik_slots[best_idx]["Not"] = f"Eski: {eski_toplam:.1f} m² (Kat {owner_eski_kat.get(owner, 0)})"

    # Kalan slotlar: MÜTEAHHİT (en üst katlardan aşağıya doğru)
    muteahhit_slots = [s for idx, s in enumerate(malik_slots) if idx not in used_idx]
    muteahhit_slots.sort(key=lambda s: -s["Kat"])
    if muteahhit_slots:
        pay_m2 = round(muteahhit_havuz / len(muteahhit_slots), 1)
        for s in muteahhit_slots:
            s["Sahip"] = "MÜTEAHHİT"
            s["m²"] = pay_m2
            s["Not"] = "Müteahhit payı (üst kat önerisi - değiştirilebilir)"

    all_slots = slots + malik_slots
    # En üstten zemine sırala
    all_slots.sort(key=lambda s: (-s["Kat"], s["Daire No"]))
    return pd.DataFrame(all_slots)

# ---------- Bina Görsel Şeması (HTML) ----------
def render_building_svg(slots_df: pd.DataFrame) -> str:
    if slots_df.empty:
        return "<p>Henüz kat yerleşimi oluşturulmadı.</p>"

    df = slots_df.copy()
    df["Kat"] = df["Kat"].apply(to_int)
    floors = sorted(df["Kat"].unique(), reverse=True)

    html = """
    <div style="font-family: Arial, sans-serif; background: #f8fafc; padding: 20px; border-radius: 12px; border: 1px solid #cbd5e1;">
      <div style="text-align:center; margin-bottom:12px;">
        <div style="font-weight:bold; font-size:18px; color:#1e293b;">YENİ BİNA KAT DAĞILIM ŞEMASI</div>
        <div style="font-size:12px; color:#64748b;">Yeni Yönetmelik: Çıkma yok — Düz cephe hattı | Turuncu: Müteahhit | Mavi/Yeşil: Kat Maliki | Sarı: Dükkan</div>
      </div>
      <div style="background:#c2410c; color:white; text-align:center; font-weight:bold; padding:8px; border-radius:8px 8px 0 0; letter-spacing:2px;">
        ▲ ÇATI (Düz Cephe — Çıkma Yok) ▲
      </div>
    """

    for kat in floors:
        kat_df = df[df["Kat"] == kat]
        floor_label = "ZEMİN KAT" if kat == 0 else f"{kat}. KAT"
        html += f"""
        <div style="display:flex; align-items:stretch; border:1px solid #94a3b8; border-top:none; background:#ffffff;">
          <div style="width:80px; background:#e2e8f0; display:flex; align-items:center; justify-content:center; font-weight:bold; font-size:12px; color:#334155; border-right:1px solid #94a3b8; padding:6px;">
            {floor_label}
          </div>
          <div style="flex:1; display:flex; flex-wrap:wrap; gap:8px; padding:8px;">
        """
        for _, row in kat_df.iterrows():
            sahip = str(row.get("Sahip", ""))
            tip = str(row.get("Tip", ""))
            m2 = row.get("m²", 0)
            no = str(row.get("Daire No", ""))
            cephe = str(row.get("Cephe", ""))
            not_ = str(row.get("Not", ""))

            if "MÜTEAHHİT" in sahip.upper():
                bg = "#fdba74"
                border = "#ea580c"
                badge = "MÜTEAHHİT"
            elif "dükkan" in tip.lower() or kat == 0:
                bg = "#fef08a"
                border = "#ca8a04"
                badge = "DÜKKAN"
            elif "dubleks" in tip.lower():
                bg = "#bbf7d0"
                border = "#16a34a"
                badge = "DUBLEKS"
            else:
                bg = "#bfdbfe"
                border = "#2563eb"
                badge = "MALİK"

            html += f"""
            <div style="flex:1; min-width:130px; background:{bg}; border:2px solid {border}; border-radius:8px; padding:8px; font-size:12px;">
              <div style="display:flex; justify-content:space-between; font-weight:bold; color:#0f172a;">
                <span>{no}</span>
                <span style="font-size:10px; background:#ffffff88; padding:1px 5px; border-radius:4px;">{badge}</span>
              </div>
              <div style="margin-top:4px; color:#1e293b; font-weight:600;">{sahip or '-'}</div>
              <div style="color:#334155;">{tip} • {cephesafe(cephe)} • {m2} m²</div>
              <div style="font-size:10px; color:#475569; margin-top:2px;">{not_}</div>
            </div>
            """
        html += "</div></div>"

    html += """
      <div style="background:#475569; color:white; text-align:center; font-size:12px; padding:6px; border-radius:0 0 8px 8px;">
        Ortak Alan / Sığınak / Asansör Girişi (Kat Karşılığı Net Emsal Üzerinden)
      </div>
    </div>
    """
    return html

def cephesafe(c: str) -> str:
    return c if c else ""

# ---------- ANA EKRAN SEKMELERİ ----------
tab1, tab2, tab3 = st.tabs([
    "1. Aşama: İmar & Paylaşım Oranı",
    "2. Aşama: Eski Bina Envanteri",
    "3. Aşama: Yeni Bina Kat Şeması & Rapor"
])

# ==========================================================
# TAB 1: 1. AŞAMA
# ==========================================================
with tab1:
    st.subheader("1. Arsa, İmar ve Paylaşım Oranı")

    with st.sidebar:
        st.header("İmar Belgesi (PDF)")
        pdf_file = st.file_uploader("İmar durumu PDF yükle", type=["pdf"])
        if pdf_file and st.button("PDF'ten Bilgileri Çıkar"):
            with tempfile.NamedTemporaryFile(delete=False, suffix=".pdf") as tmp:
                tmp.write(pdf_file.getvalue())
                text = read_pdf_text(tmp.name)
            extracted = extract_pdf_fields(text)
            if extracted:
                for k, v in extracted.items():
                    if k in ("parsel_alan_m2",):
                        st.session_state.stage1["parsel_alan"] = to_float(v)
                    elif k in ("taks", "kaks", "yencok"):
                        st.session_state.stage1[k] = to_float(v)
                    elif k == "kat_adedi":
                        st.session_state.stage1["kat_adedi"] = to_int(v)
                    else:
                        st.session_state.stage1[k] = str(v)
                st.success(f"PDF'ten {len(extracted)} alan çıkarıldı. Kontrol edip onaylayın.")
            else:
                st.warning("PDF metni okunamadı veya alan bulunamadı. Manuel girebilirsiniz.")

    c1, c2, c3, c4 = st.columns(4)
    s1 = st.session_state.stage1
    s1["ilce"] = c1.text_input("İlçe", s1["ilce"])
    s1["mahalle"] = c2.text_input("Mahalle (bölge önerisi için)", s1["mahalle"])
    s1["ada"] = c3.text_input("Ada", s1["ada"])
    s1["parsel"] = c4.text_input("Parsel", s1["parsel"])

    c5, c6, c7, c8 = st.columns(4)
    s1["parsel_alan"] = c5.number_input("Parsel Alanı (m², terk sonrası)", min_value=1.0, value=to_float(s1["parsel_alan"]))
    s1["taks"] = c6.number_input("TAKS", min_value=0.01, max_value=1.0, value=to_float(s1["taks"]), step=0.01)
    s1["kaks"] = c7.number_input("KAKS / Emsal", min_value=0.1, max_value=10.0, value=to_float(s1["kaks"]), step=0.01)
    s1["yencok"] = c8.number_input("Yençok (m)", min_value=0.0, value=to_float(s1["yencok"]), step=1.0)

    c9, c10, c11 = st.columns(3)
    s1["kat_adedi"] = c9.number_input("Kat Adedi (Zemin hariç)", min_value=1, value=to_int(s1["kat_adedi"]))
    s1["ortak_alan"] = c10.number_input("Ortak Alan / Sığınak Düşümü (m²)", min_value=0.0, value=to_float(s1["ortak_alan"]))

    # Bölge önerisi
    onerilen_key = propose_region(s1["mahalle"])
    if not REGIONS[onerilen_key]["aktif"]:
        onerilen_key = "genel_kadikoy"

    region_keys = [k for k, v in REGIONS.items() if v["aktif"]]
    secili_idx = region_keys.index(s1["region_key"]) if s1["region_key"] in region_keys else 0
    s1["region_key"] = c11.selectbox(
        "Bölge Kuralı",
        options=region_keys,
        index=secili_idx,
        format_func=lambda k: REGIONS[k]["name"]
    )
    reg = REGIONS[s1["region_key"]]

    s1["malik_payi"] = st.slider(
        "Kat Malikleri Payı (%) — Müteahhit Payı: %{}".format(round((1 - reg["malik_default"]) * 100)),
        min_value=0.40, max_value=0.75,
        value=to_float(s1["malik_payi"], reg["malik_default"]),
        step=0.01,
        format="%.2f"
    )

    # Hesaplamalar
    taban_alan = s1["parsel_alan"] * s1["taks"]
    toplam_emsal = s1["parsel_alan"] * s1["kaks"]
    net_emsal = max(0.0, toplam_emsal - s1["ortak_alan"])
    malik_havuz = net_emsal * s1["malik_payi"]
    muteahhit_havuz = net_emsal * (1.0 - s1["malik_payi"])

    st.markdown("---")
    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Taban Alanı (TAKS)", f"{taban_alan:,.2f} m²".replace(",", "."))
    m2.metric("Toplam Emsal (KAKS)", f"{toplam_emsal:,.2f} m²".replace(",", "."))
    m3.metric("Net Dağıtılabilir Emsal", f"{net_emsal:,.2f} m²".replace(",", "."))
    m4.metric("Yaklaşık Kat Sayısı (TAKS'e göre)", f"{max(1, int(toplam_emsal / max(1, taban_alan)))} Kat")

    p1, p2 = st.columns(2)
    p1.success(f"**Kat Malikleri Toplam Hakkı (%{s1['malik_payi']*100:.1f}):** {malik_havuz:,.2f} m²".replace(",", "."))
    p2.warning(f"**Müteahhit Toplam Hakkı (%{(1-s1['malik_payi'])*100:.1f}):** {muteahhit_havuz:,.2f} m²".replace(",", "."))

    if st.button("1. Aşama Oranlarını Onayla ve Kilitle", type="primary"):
        s1["approved"] = True
        st.success("1. Aşama onaylandı. 2. Aşama'ya geçebilirsiniz.")

# ==========================================================
# TAB 2: ESKİ BİNA ENVANTERİ
# ==========================================================
with tab2:
    st.subheader("2. Eski Bina Bağımsız Bölüm Envanteri")
    st.info("Eski binadaki daire, dükkan ve dubleksleri satır satır girin. Sistem her malikin m²'sini ve yeni bina hakkını hesaplar.")

    if st.button("Örnek Veriyi Yükle (10 Daire + Dükkan + Dubleks)"):
        st.session_state.units_df = pd.DataFrame([
            {"ID": f"B{i}", "Malik": f"Malik {i}", "Cins": "Mesken", "Kat": (i % 8) + 1, "Eski m²": 103.5, "Cephe": "Ön" if i % 2 else "Arka"}
            for i in range(1, 9)
        ] + [
            {"ID": "B9", "Malik": "Dükkan Sahibi 1", "Cins": "Dükkan", "Kat": 0, "Eski m²": 60.0, "Cephe": "Cadde"},
            {"ID": "B10", "Malik": "Dükkan Sahibi 2", "Cins": "Dükkan", "Kat": 0, "Eski m²": 80.0, "Cephe": "Cadde"},
            {"ID": "B11", "Malik": "Dubleks Sahibi", "Cins": "Dubleks", "Kat": 10, "Eski m²": 160.0, "Cephe": "Ön"},
        ])
        st.rerun()

    edited_units = st.data_editor(
        st.session_state.units_df,
        num_rows="dynamic",
        use_container_width=True,
        key="units_editor",
        column_config={
            "Cins": st.column_config.SelectboxColumn("Cins", options=["Mesken", "Dükkan", "Dubleks"]),
            "Eski m²": st.column_config.NumberColumn("Eski m²", min_value=1.0, step=1.0),
            "Kat": st.column_config.NumberColumn("Kat", min_value=0, step=1),
        }
    )
    st.session_state.units_df = edited_units

    toplam_eski_m2 = edited_units["Eski m²"].apply(to_float).sum()
    st.write(f"**Toplam Eski İnşaat Alanı:** {toplam_eski_m2:,.2f} m² | **Bağımsız Bölüm Sayısı:** {len(edited_units)}".replace(",", "."))

# ==========================================================
# TAB 3: YENİ BİNA ŞEMASI & RAPOR
# ==========================================================
with tab3:
    st.subheader("3. Yeni Bina Kat Yerleşimi ve Görsel Şema")

    if not st.session_state.stage1.get("approved"):
        st.warning("Önce 1. Aşama'yı onaylamanız önerilir. Yine de önizleme oluşturabilirsiniz.")

    if st.button("Yeni Bina Kat Yerleşimini Otomatik Oluştur (Üst Katlar Müteahhit Önerisi)", type="primary"):
        st.session_state.slots_df = generate_floor_slots(st.session_state.stage1, st.session_state.units_df)
        st.success("Yerleşim oluşturuldu. Aşağıdaki tablodan istediğiniz daireyi/maliki değiştirebilirsiniz.")

    if not st.session_state.slots_df.empty:
        st.markdown("### Kat / Daire Atama Tablosu (Serbestçe Değiştirilebilir)")
        st.caption("İpucu: 'Sahip' hücresine 'MÜTEAHHİT' yazarak veya silerek istediğiniz katı müteahhide/malike verebilirsiniz.")

        edited_slots = st.data_editor(
            st.session_state.slots_df,
            num_rows="dynamic",
            use_container_width=True,
            key="slots_editor",
            column_config={
                "Kat": st.column_config.NumberColumn("Kat", min_value=0, step=1),
                "Tip": st.column_config.SelectboxColumn("Tip", options=["Mesken", "Dükkan", "Dubleks"]),
                "Sahip": st.column_config.TextColumn("Sahip (Malik Adı veya MÜTEAHHİT)"),
                "m²": st.column_config.NumberColumn("m²", min_value=10.0, step=0.5),
            }
        )
        st.session_state.slots_df = edited_slots

        # Toplam kontroller
        toplam_yeni = edited_slots["m²"].apply(to_float).sum()
        muteahhit_m2 = edited_slots[edited_slots["Sahip"].str.upper().str.contains("MÜTEAHHİT")]["m²"].apply(to_float).sum()
        malik_m2 = toplam_yeni - muteahhit_m2

        k1, k2, k3 = st.columns(3)
        k1.metric("Yeni Toplam m²", f"{toplam_yeni:,.1f}".replace(",", "."))
        k2.metric("Malik Toplam m²", f"{malik_m2:,.1f}".replace(",", "."))
        k3.metric("Müteahhit Toplam m²", f"{muteahhit_m2:,.1f}".replace(",", "."))

        st.markdown("### Görsel Bina Kat Şeması")
        svg_html = render_building_svg(edited_slots)
        st.markdown(svg_html, unsafe_allow_html=True)

        # İndirme butonları
        csv_data = edited_slots.to_csv(index=False).encode("utf-8")
        st.download_button("Kat Yerleşimini CSV İndir", csv_data, "kat_yerlesimi.csv", "text/csv")
    else:
        st.info("Yukarıdaki butona basarak otomatik kat yerleşimini oluşturun.")
