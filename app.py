from __future__ import annotations

import json
import re
import tempfile
from dataclasses import dataclass, field, asdict
from datetime import datetime
from enum import Enum
from typing import Any, Optional

import streamlit as st

# ---------- Sayfa ----------
st.set_page_config(page_title="Kadıköy Teklif Motoru", layout="wide")
st.title("Kadıköy Kentsel Dönüşüm Teklif Motoru — 1. Aşama")
st.caption("Öneri → Onay → Kesin Hesap. Fikirtepe modülü bu sürümde devre dışıdır.")


# ---------- Yardımcılar ----------
def tr_normalize(s: str) -> str:
    s = (s or "").strip().lower()
    for a, b in {"ı": "i", "ş": "s", "ğ": "g", "ü": "u", "ö": "o", "ç": "c"}.items():
        s = s.replace(a, b)
    return s


def fmt_tr(x, nd=2) -> str:
    if x is None:
        return ""
    s = f"{x:,.{nd}f}"
    return s.replace(",", "X").replace(".", ",").replace("X", ".")


def _to_float(s: str) -> float:
    s = s.strip().replace(" ", "")
    if "," in s and "." in s:
        s = s.replace(".", "").replace(",", ".")
    else:
        s = s.replace(",", ".")
    return float(s)


# ---------- Modeller ----------
class Source(str, Enum):
    PDF = "pdf"
    USER = "user"
    PROPOSAL = "proposal"
    DEFAULT = "default"
    MISSING = "missing"


@dataclass
class Field:
    key: str
    label: str
    value: Any = None
    source: Source = Source.MISSING
    approved: bool = False
    page: Optional[int] = None
    snippet: Optional[str] = None
    note: Optional[str] = None


@dataclass
class ApprovalEvent:
    key: str
    label: str
    old_value: Any
    new_value: Any
    source: str
    action: str
    timestamp: str = field(default_factory=lambda: datetime.now().strftime("%Y-%m-%d %H:%M:%S"))


@dataclass
class Parcel:
    ilce: str = "Kadıköy"
    mahalle: str = ""
    ada: str = ""
    parsel: str = ""
    parsel_alan_m2: float = 0.0
    taks: float = 0.0
    kaks: float = 0.0
    yencok: float = 0.0
    kat_adedi: int = 0


@dataclass
class ExistingUnit:
    id: str
    tur: str = "daire"
    m2: float = 0.0
    kat: int = 0
    cephe: str = "ara"
    manzara: str = "yok"
    balkon: bool = False
    otopark: bool = False
    arsa_payi: Optional[float] = None
    malik_adi: Optional[str] = None


@dataclass
class NewSlot:
    id: str
    tur: str = "daire"
    kat: int = 0
    cephe: str = "ara"
    manzara: str = "yok"
    balkon: bool = True
    otopark: bool = True
    katsayi: float = 1.0
    m2: float = 0.0


@dataclass
class RegionRule:
    key: str
    name: str
    malik_payi_default: float
    malik_payi_min: float
    malik_payi_max: float
    brut_katsayi: float
    ortalama_daire_m2: float
    serefiye: dict
    aktif: bool = True
    not_: str = ""


@dataclass
class MalikRow:
    malik_id: str
    malik_adi: str
    mevcut_tur: str
    mevcut_m2: float
    mevcut_katsayi: float
    mevcut_deger_puani: float
    hisse: float
    malik_m2_hakki: float
    yeni_slot_id: str
    yeni_kat: int
    yeni_cephe: str
    yeni_manzara: str
    yeni_katsayi: float
    yeni_m2_onerisi: float
    yeni_deger_puani: float
    deger_farki: float
    m2_farki: float
    not_: str = ""


@dataclass
class OfferResult:
    parcel: Parcel
    region: RegionRule
    malik_payi: float
    brut_katsayi: float
    emsal_alan: float
    brut_alan: float
    malik_m2: float
    muteahhit_m2: float
    rows: list[MalikRow]
    warnings: list[str] = field(default_factory=list)
    approvals: list[ApprovalEvent] = field(default_factory=list)


class MissingDataError(Exception):
    pass


class ApprovalGate:
    def __init__(self):
        self.fields: dict[str, Field] = {}
        self.events: list[ApprovalEvent] = []

    def _event(self, key, label, old, new, source, action):
        self.events.append(ApprovalEvent(key=key, label=label, old_value=old,
                                         new_value=new, source=source, action=action))

    def register(self, f: Field):
        self.fields[f.key] = f

    def propose(self, key, label, value, source=Source.PROPOSAL, page=None, snippet=None, note=None):
        f = Field(key=key, label=label, value=value, source=source,
                  approved=False, page=page, snippet=snippet, note=note)
        self.fields[key] = f
        self._event(key, label, None, value, source.value, "propose")
        return f

    def approve(self, key, value=None):
        f = self.fields[key]
        old = f.value
        if value is not None:
            f.value = value
            f.source = Source.USER
            action = "modify"
        else:
            action = "approve"
        f.approved = True
        self._event(key, f.label, old, f.value, f.source.value, action)

    def require(self, keys):
        missing = []
        for k in keys:
            f = self.fields.get(k)
            if not f or not f.approved:
                missing.append(k)
                continue
            if f.value is None or f.value == "" or (isinstance(f.value, list) and len(f.value) == 0):
                missing.append(k)
        if missing:
            labels = [self.fields[k].label if k in self.fields else k for k in missing]
            raise MissingDataError("Eksik/onaysız veri: " + ", ".join(labels))


# ---------- PDF ----------
def read_pages(path: str) -> list[tuple[int, str]]:
    try:
        import pdfplumber
        with pdfplumber.open(path) as pdf:
            return [(i + 1, page.extract_text() or "") for i, page in enumerate(pdf.pages)]
    except ImportError:
        try:
            from pypdf import PdfReader
            reader = PdfReader(path)
            return [(i + 1, (p.extract_text() or "")) for i, p in enumerate(reader.pages)]
        except ImportError as e:
            raise RuntimeError("PDF okumak için 'pdfplumber' veya 'pypdf' kurun.") from e


PATTERNS = {
    "ada": (r"(?i)\bAda\b\s*[:\-]?\s*(\d+)", str),
    "parsel": (r"(?i)\bParsel\b\s*[:\-]?\s*(\d+)", str),
    "parsel_alan_m2": (r"(?i)\bParsel\s+Alan[ıi]\b\s*[:\-]?\s*([0-9]+(?:[.,][0-9]+)?)", float),
    "taks": (r"(?i)\bTAKS\b\s*[:\-]?\s*([0-9]+(?:[.,][0-9]+)?)", float),
    "kaks": (r"(?i)\b(?:KAKS|Emsal)\b\s*[:\-]?\s*([0-9]+(?:[.,][0-9]+)?)", float),
    "yencok": (r"(?i)\bYen[çc]ok\b\s*[:\-]?\s*([0-9]+(?:[.,][0-9]+)?)", float),
    "kat_adedi": (r"(?i)\bKat\s+Adedi\b\s*[:\-]?\s*(\d+)", int),
}

LABELS = {
    "ilce": "İlçe", "mahalle": "Mahalle", "ada": "Ada", "parsel": "Parsel",
    "parsel_alan_m2": "Parsel Alanı (m²)", "taks": "TAKS", "kaks": "KAKS / Emsal",
    "yencok": "Yençok", "kat_adedi": "Kat Adedi",
}


def extract_fields(pages: list[tuple[int, str]]) -> dict[str, Field]:
    out: dict[str, Field] = {}
    for key, (pattern, cast) in PATTERNS.items():
        matches = []
        for page_no, text in pages:
            for m in re.finditer(pattern, text):
                raw = m.group(1)
                val = cast(raw) if cast is str else cast(_to_float(raw))
                line_start = text.rfind("\n", 0, m.start()) + 1
                line_end = text.find("\n", m.end())
                snippet = text[line_start: line_end if line_end != -1 else len(text)].strip()
                matches.append((page_no, val, snippet))
        if matches:
            page_no, val, snippet = matches[0]
            note = f"Birden fazla eşleşme var ({len(matches)}); ilk eşleşme önerildi." if len(matches) > 1 else None
            out[key] = Field(key=key, label=LABELS[key], value=val, source=Source.PDF,
                             approved=False, page=page_no, snippet=snippet, note=note)
        else:
            out[key] = Field(key=key, label=LABELS[key], value=None, source=Source.MISSING,
                             approved=False, note="PDF'te bulunamadı; kullanıcı girmeli.")
    return out


# ---------- Bölgeler ----------
SEREFIYE_DEFAULT = {
    "kat": {"zemin": 0.95, "1": 0.97, "2_4": 1.00, "5_7": 1.03, "8_plus": 1.06},
    "cephe": {"cadde": 1.05, "bahce": 1.03, "ara": 1.00, "kor": 0.97},
    "manzara": {"deniz": 1.10, "park": 1.05, "yok": 1.00},
    "tur": {"daire": 1.00, "dukkan": 1.15},
    "balkon": {"var": 1.02, "yok": 1.00},
    "otopark": {"var": 1.03, "yok": 1.00},
}

REGIONS = {
    "sahil_prestij": RegionRule(
        key="sahil_prestij",
        name="Sahil / Prestij Aks (Bağdat Cad., Caddebostan, Suadiye, Fenerbahçe)",
        malik_payi_default=0.60, malik_payi_min=0.55, malik_payi_max=0.65,
        brut_katsayi=1.30, ortalama_daire_m2=120, serefiye=SEREFIYE_DEFAULT,
        not_="Varsayılan oranlar saha doğrulaması ile güncellenmelidir.",
    ),
    "ic_kesim": RegionRule(
        key="ic_kesim",
        name="İç Kesim (Göztepe, Erenköy, Bostancı iç sokaklar, Koşuyolu, Acıbadem)",
        malik_payi_default=0.57, malik_payi_min=0.52, malik_payi_max=0.62,
        brut_katsayi=1.30, ortalama_daire_m2=110, serefiye=SEREFIYE_DEFAULT,
        not_="Varsayılan oranlar saha doğrulaması ile güncellenmelidir.",
    ),
    "genel_kadikoy": RegionRule(
        key="genel_kadikoy",
        name="Genel Kadıköy (fallback)",
        malik_payi_default=0.55, malik_payi_min=0.50, malik_payi_max=0.60,
        brut_katsayi=1.30, ortalama_daire_m2=105, serefiye=SEREFIYE_DEFAULT,
        not_="Mahalle eşleşmezse kullanılır; saha doğrulaması gerekir.",
    ),
    "fikirtepe": RegionRule(
        key="fikirtepe",
        name="Fikirtepe (bu sürümde devre dışı)",
        malik_payi_default=0.50, malik_payi_min=0.50, malik_payi_max=0.50,
        brut_katsayi=1.30, ortalama_daire_m2=100, serefiye=SEREFIYE_DEFAULT,
        aktif=False, not_="Fikirtepe modülü sonraki sürüme bırakıldı.",
    ),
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
    return MAHALLE_REGION.get(tr_normalize(mahalle), "genel_kadikoy")


# ---------- Motor ----------
def _kat_key(kat: int) -> str:
    if kat <= 0: return "zemin"
    if kat == 1: return "1"
    if 2 <= kat <= 4: return "2_4"
    if 5 <= kat <= 7: return "5_7"
    return "8_plus"


def _katsayi(attrs, serefiye: dict) -> float:
    k = 1.0
    k *= serefiye.get("kat", {}).get(_kat_key(attrs.kat), 1.0)
    k *= serefiye.get("cephe", {}).get(attrs.cephe, 1.0)
    k *= serefiye.get("manzara", {}).get(attrs.manzara, 1.0)
    k *= serefiye.get("tur", {}).get(attrs.tur, 1.0)
    k *= serefiye.get("balkon", {}).get("var" if attrs.balkon else "yok", 1.0)
    k *= serefiye.get("otopark", {}).get("var" if attrs.otopark else "yok", 1.0)
    return max(0.80, min(1.30, k))


def propose_slots(parcel: Parcel, region: RegionRule, n: int, dukkan_sayisi: int) -> list[NewSlot]:
    max_kat = parcel.kat_adedi or 8
    cephe_cycle = ["cadde", "bahce", "ara"]
    manzara_cycle = ["deniz", "park", "yok"] if region.key == "sahil_prestij" else ["park", "yok", "yok"]
    slots = []
    for i in range(n):
        tur = "dukkan" if i < dukkan_sayisi else "daire"
        kat = 0 if tur == "dukkan" else 1 + (i % max_kat)
        cephe = "cadde" if tur == "dukkan" else cephe_cycle[i % len(cephe_cycle)]
        manzara = "yok" if tur == "dukkan" else manzara_cycle[i % len(manzara_cycle)]
        s = NewSlot(id=f"Y{i+1}", tur=tur, kat=kat, cephe=cephe,
                    manzara=manzara, balkon=(tur == "daire"), otopark=True)
        s.katsayi = _katsayi(s, region.serefiye)
        slots.append(s)
    return slots


def _group_units(units: list[ExistingUnit], serefiye: dict):
    groups = {}
    for u in units:
        key = (u.malik_adi or "").strip() or u.id
        groups.setdefault(key, {"id": key, "adi": key, "units": []})["units"].append(u)
    out = []
    for g in groups.values():
        us = g["units"]
        m2 = sum(u.m2 for u in us)
        weighted = sum(u.m2 * _katsayi(u, serefiye) for u in us) / m2 if m2 else 0.0
        tur = "dukkan" if all(u.tur == "dukkan" for u in us) else "daire"
        out.append({"id": g["id"], "adi": g["adi"], "units": us, "m2": m2,
                    "katsayi": weighted, "tur": tur})
    return out


def compute_offer(parcel: Parcel, region: RegionRule, malik_payi: float, brut_katsayi: float,
                  units: list[ExistingUnit], planned_slots: list[NewSlot] | None = None,
                  use_arsa_payi: bool = False, approvals=None) -> OfferResult:
    warnings = []
    if not parcel.parsel_alan_m2 or not parcel.kaks:
        raise ValueError("Parsel alanı ve KAKS zorunludur.")
    if not units:
        raise ValueError("Mevcut bağımsız bölüm listesi boş olamaz.")
    if malik_payi < region.malik_payi_min or malik_payi > region.malik_payi_max:
        warnings.append(f"Malik payı %{malik_payi*100:.1f}, bölge aralığı (%{region.malik_payi_min*100:.0f}-%{region.malik_payi_max*100:.0f}) dışında.")
    if not region.aktif:
        warnings.append(f"{region.name} bu sürümde devre dışı; sonuçlar örnek amaçlıdır.")

    emsal_alan = parcel.parsel_alan_m2 * parcel.kaks
    brut_alan = emsal_alan * brut_katsayi
    malik_m2 = brut_alan * malik_payi
    muteahhit_m2 = brut_alan - malik_m2

    groups = _group_units(units, region.serefiye)
    if use_arsa_payi and not all(u.arsa_payi is not None for u in units):
        warnings.append("Arsa payı tüm birimlerde yok; değer puanına göre hesaplandı.")
        use_arsa_payi = False

    for g in groups:
        if use_arsa_payi:
            g["hak_puani"] = sum(u.arsa_payi or 0.0 for u in g["units"])
        else:
            g["hak_puani"] = sum(u.m2 * _katsayi(u, region.serefiye) for u in g["units"])

    toplam_hak = sum(g["hak_puani"] for g in groups) or 1.0
    for g in groups:
        g["hisse"] = g["hak_puani"] / toplam_hak
        g["hedef_m2"] = malik_m2 * g["hisse"]

    if planned_slots is None:
        dukkan_sayisi = sum(1 for g in groups if g["tur"] == "dukkan")
        slots = propose_slots(parcel, region, len(groups), dukkan_sayisi)
    else:
        slots = planned_slots
        if len(slots) < len(groups):
            raise ValueError("Planlanan bağımsız bölüm sayısı, malik grubu sayısından az olamaz.")

    assigned = {}
    for tur in ("dukkan", "daire"):
        gs = [g for g in groups if g["tur"] == tur]
        ss = [s for s in slots if s.tur == tur]
        if len(gs) != len(ss):
            warnings.append(f"{tur} için malik grubu ({len(gs)}) ve slot ({len(ss)}) sayısı eşit değil; eşleşenler atandı.")
        gs.sort(key=lambda g: g["hedef_m2"], reverse=True)
        ss.sort(key=lambda s: s.katsayi)
        for g, s in zip(gs, ss):
            assigned[g["id"]] = s

    for g in groups:
        if g["id"] not in assigned:
            assigned[g["id"]] = NewSlot(id="YOK", tur=g["tur"], kat=0, cephe="ara",
                                        manzara="yok", balkon=False, otopark=False, katsayi=1.0)
            warnings.append(f"{g['adi']} için planlanan slot yok; nötr katsayı ile gösterildi.")

    raw_sum = 0.0
    for g in groups:
        s = assigned[g["id"]]
        g["raw"] = g["hedef_m2"] / s.katsayi if s.katsayi else g["hedef_m2"]
        raw_sum += g["raw"]
    F = malik_m2 / raw_sum if raw_sum else 1.0

    rows = []
    toplam_yeni_deger = 0.0
    for g in groups:
        s = assigned[g["id"]]
        yeni_m2 = g["raw"] * F
        yeni_deger = yeni_m2 * s.katsayi
        toplam_yeni_deger += yeni_deger
        rows.append((g, s, yeni_m2, yeni_deger))

    ortalama_deger = toplam_yeni_deger / malik_m2 if malik_m2 else 0.0
    malik_rows = []
    for g, s, yeni_m2, yeni_deger in sorted(rows, key=lambda x: x[0]["hisse"], reverse=True):
        hedef_deger = g["hedef_m2"] * ortalama_deger
        malik_rows.append(MalikRow(
            malik_id=g["id"], malik_adi=g["adi"], mevcut_tur=g["tur"],
            mevcut_m2=round(g["m2"], 2), mevcut_katsayi=round(g["katsayi"], 4),
            mevcut_deger_puani=round(g["hak_puani"], 2),
            hisse=round(g["hisse"], 6), malik_m2_hakki=round(g["hedef_m2"], 2),
            yeni_slot_id=s.id, yeni_kat=s.kat, yeni_cephe=s.cephe, yeni_manzara=s.manzara,
            yeni_katsayi=round(s.katsayi, 4), yeni_m2_onerisi=round(yeni_m2, 2),
            yeni_deger_puani=round(yeni_deger, 2),
            deger_farki=round(yeni_deger - hedef_deger, 2),
            m2_farki=round(yeni_m2 - g["hedef_m2"], 2),
            not_="Karma kullanım" if len({u.tur for u in g["units"]}) > 1 else "",
        ))

    return OfferResult(
        parcel=parcel, region=region, malik_payi=malik_payi, brut_katsayi=brut_katsayi,
        emsal_alan=round(emsal_alan, 2), brut_alan=round(brut_alan, 2),
        malik_m2=round(malik_m2, 2), muteahhit_m2=round(muteahhit_m2, 2),
        rows=malik_rows, warnings=warnings, approvals=approvals or [],
    )


# ---------- Rapor ----------
def _table(headers, rows):
    out = ["| " + " | ".join(headers) + " |", "|" + "|".join(["---"] * len(headers)) + "|"]
    for r in rows:
        out.append("| " + " | ".join(str(x) for x in r) + " |")
    return "\n".join(out)


def result_to_markdown(result: OfferResult) -> str:
    p = result.parcel
    lines = ["# Kentsel Dönüşüm Teklif Özeti (1. Aşama)", ""]
    lines.append(f"**Bölge:** {result.region.name}  ")
    lines.append(f"**Ada/Parsel:** {p.ada}/{p.parsel} — {p.mahalle}, {p.ilce}  ")
    lines.append(f"**Tarih:** {result.approvals[-1].timestamp if result.approvals else ''}")
    lines.append("")
    lines.append("## 1. Parsel ve İmar")
    lines.append(_table(["Alan", "Değer"], [
        ["Parsel Alanı (m²)", fmt_tr(p.parsel_alan_m2)],
        ["TAKS", fmt_tr(p.taks, 2)],
        ["KAKS / Emsal", fmt_tr(p.kaks, 2)],
        ["Yençok", fmt_tr(p.yencok, 1)],
        ["Kat Adedi", p.kat_adedi],
    ]))
    lines.append("")
    lines.append("## 2. Paylaşım Önerisi")
    lines.append(_table(["Kalem", "Değer"], [
        ["Malik Payı", f"%{fmt_tr(result.malik_payi * 100, 1)}"],
        ["Müteahhit Payı", f"%{fmt_tr((1 - result.malik_payi) * 100, 1)}"],
        ["Brüt Katsayı", fmt_tr(result.brut_katsayi, 2)],
        ["Bölge Aralığı", f"%{fmt_tr(result.region.malik_payi_min * 100, 0)} - %{fmt_tr(result.region.malik_payi_max * 100, 0)}"],
    ]))
    lines.append("")
    lines.append("## 3. Hesap Özeti")
    lines.append(_table(["Kalem", "m²"], [
        ["Emsal İnşaat Alanı", fmt_tr(result.emsal_alan)],
        ["Brüt İnşaat Alanı", fmt_tr(result.brut_alan)],
        ["Malik Toplam Hakkı", fmt_tr(result.malik_m2)],
        ["Müteahhit Payı", fmt_tr(result.muteahhit_m2)],
    ]))
    lines.append("")
    lines.append("## 4. Dağılım Şeması")
    rows = []
    for r in result.rows:
        rows.append([
            r.malik_adi, f"{r.mevcut_tur} {fmt_tr(r.mevcut_m2)} m²",
            f"%{fmt_tr(r.hisse * 100, 1)}", fmt_tr(r.malik_m2_hakki),
            f"{r.yeni_slot_id} / kat {r.yeni_kat} / {r.yeni_cephe} / {r.yeni_manzara}",
            fmt_tr(r.yeni_katsayi, 3), fmt_tr(r.yeni_m2_onerisi),
            fmt_tr(r.m2_farki), fmt_tr(r.deger_farki),
        ])
    lines.append(_table(["Malik", "Mevcut", "Hisse", "m² Hakkı", "Yeni Slot", "Şerefiye", "Yeni m²", "m² Farkı", "Değer Farkı"], rows))
    lines.append("")
    lines.append("> Dağılım şeması öneridir; şerefiye katsayıları ve slot atamaları kullanıcı tarafından değiştirilebilir.")
    lines.append("")
    if result.approvals:
        lines.append("## 5. Onay Kayıtları")
        lines.append(_table(["Alan", "Eski", "Yeni", "Kaynak", "İşlem", "Zaman"], [
            [e.label, e.old_value, e.new_value, e.source, e.action, e.timestamp] for e in result.approvals
        ]))
        lines.append("")
    if result.warnings:
        lines.append("## 6. Uyarılar")
        for w in result.warnings:
            lines.append(f"- {w}")
        lines.append("")
    lines.append("---")
    lines.append("Fikirtepe modülü bu sürümde devre dışıdır; sonraki aşamada ayrı kural setiyle eklenecektir.")
    return "\n".join(lines)


# ---------- Arayüz ----------
if "gate" not in st.session_state:
    st.session_state.gate = ApprovalGate()
gate: ApprovalGate = st.session_state.gate

with st.sidebar:
    st.header("Veri Girişi")
    uploaded = st.file_uploader("İmar belgesi PDF yükle", type=["pdf"])
    if uploaded is not None and st.button("PDF'ten verileri çıkar"):
        with tempfile.NamedTemporaryFile(delete=False, suffix=".pdf") as tmp:
            tmp.write(uploaded.getvalue())
            pages = read_pages(tmp.name)
        for f in extract_fields(pages).values():
            gate.register(f)
        st.success("PDF'ten veriler çıkarıldı. Ana ekranda onaylayın.")
    st.divider()
    st.caption("Çıkarılan her alan onay bekler. Onaylanmayan veri kesin hesaba girmez.")

st.subheader("1) Parsel / İmar Verileri — Onay")
cols = st.columns(3)
field_order = ["ilce", "mahalle", "ada", "parsel", "parsel_alan_m2", "taks", "kaks", "yencok", "kat_adedi"]
for i, key in enumerate(field_order):
    with cols[i % 3]:
        f = gate.fields.get(key)
        default_val = "Kadıköy" if key == "ilce" else ""
        if f is None:
            val = st.text_input(LABELS[key], value=default_val, key=f"in_{key}")
            if val and st.button(f"{LABELS[key]} onayla", key=f"btn_{key}"):
                cast = int if key == "kat_adedi" else (str if key in ("ilce", "mahalle", "ada", "parsel") else float)
                gate.propose(key, LABELS[key], cast(val.replace(",", ".") if cast is not str else val), Source.USER)
                gate.approve(key)
        elif not f.approved:
            val = st.text_input(f.label, value="" if f.value is None else str(f.value), key=f"in_{key}")
            if f.page:
                st.caption(f"Kaynak: PDF s.{f.page}")
            if f.snippet:
                st.code(f.snippet, language=None)
            if f.note:
                st.info(f.note)
            if st.button(f"{f.label} onayla", key=f"btn_{key}"):
                cast = int if key == "kat_adedi" else (str if key in ("ilce", "mahalle", "ada", "parsel") else float)
                gate.approve(key, cast(val.replace(",", ".") if cast is not str else val))
        else:
            st.success(f"{f.label}: {f.value}")

st.divider()
st.subheader("2) Mevcut Bağımsız Bölümler")
if "units" not in gate.fields or not gate.fields["units"].approved:
    if st.button("Demo birimleri yükle"):
        demo_units = [
            ExistingUnit("B1", "daire", 100, 3, "cadde", "deniz", True, False, None, "Ayşe Yılmaz"),
            ExistingUnit("B2", "daire", 90, 2, "ara", "yok", True, False, None, "Mehmet Demir"),
            ExistingUnit("B3", "daire", 110, 5, "cadde", "deniz", True, True, None, "Ayşe Yılmaz"),
            ExistingUnit("B4", "dukkan", 45, 0, "cadde", "yok", False, False, None, "Kafe Ltd."),
        ]
        gate.propose("units", "Mevcut bağımsız bölümler", demo_units, Source.USER)
        gate.approve("units")
        st.rerun()
    with st.form("unit_form", clear_on_submit=True):
        c1, c2, c3, c4 = st.columns(4)
        uid = c1.text_input("ID", "B1")
        tur = c2.selectbox("Tür", ["daire", "dukkan"])
        m2 = c3.number_input("m²", min_value=1.0, value=100.0)
        kat = c4.number_input("Kat", min_value=0, value=3)
        c5, c6 = st.columns(2)
        cephe = c5.selectbox("Cephe", ["cadde", "bahce", "ara", "kor"])
        manzara = c6.selectbox("Manzara", ["deniz", "park", "yok"])
        c7, c8, c9 = st.columns(3)
        balkon = c7.checkbox("Balkon")
        otopark = c8.checkbox("Otopark")
        malik = c9.text_input("Malik adı", "")
        if st.form_submit_button("Birim ekle"):
            gate.fields.setdefault("units", Field(key="units", label="Mevcut bağımsız bölümler", value=[], source=Source.USER, approved=True))
            gate.fields["units"].value.append(ExistingUnit(uid, tur, m2, kat, cephe, manzara, balkon, otopark, None, malik or None))
            st.success("Birim eklendi.")
else:
    st.success(f"{len(gate.fields['units'].value)} mevcut bağımsız bölüm onaylandı.")

st.divider()
st.subheader("3) Bölge ve Paylaşım Önerisi")
mahalle_val = gate.fields.get("mahalle").value if gate.fields.get("mahalle") and gate.fields["mahalle"].approved else ""
if "region" not in gate.fields or not gate.fields["region"].approved:
    region_key = propose_region(str(mahalle_val))
    reg = REGIONS[region_key]
    st.info(f"Mahalleye göre bölge önerisi: **{reg.name}**")
    if st.button("Bölge önerisini onayla"):
        gate.propose("region", "Bölge", region_key, Source.PROPOSAL, note=reg.not_)
        gate.approve("region")
        gate.propose("malik_payi", "Malik payı", reg.malik_payi_default, Source.PROPOSAL,
                     note=f"Bölge aralığı: %{reg.malik_payi_min*100:.0f}-%{reg.malik_payi_max*100:.0f}")
        gate.approve("malik_payi")
        gate.propose("brut_katsayi", "Brüt katsayı", reg.brut_katsayi, Source.PROPOSAL)
        gate.approve("brut_katsayi")
        gate.propose("serefiye", "Şerefiye katsayıları", reg.serefiye, Source.PROPOSAL)
        gate.approve("serefiye")
        st.rerun()
else:
    reg = REGIONS[gate.fields["region"].value]
    st.success(f"Bölge: {reg.name}")
    st.success(f"Malik payı: %{gate.fields['malik_payi'].value*100:.1f}")
    st.success(f"Brüt katsayı: {gate.fields['brut_katsayi'].value}")

st.divider()
st.subheader("4) Kesin Hesap ve Dağılım Şeması")
if st.button("Kesin Hesabı Oluştur", type="primary"):
    try:
        gate.require(["ilce", "mahalle", "parsel_alan_m2", "kaks", "region", "malik_payi", "brut_katsayi", "units", "serefiye"])
    except MissingDataError as e:
        st.error(str(e))
    else:
        parcel = Parcel(
            ilce=str(gate.fields["ilce"].value),
            mahalle=str(gate.fields["mahalle"].value),
            ada=str(gate.fields.get("ada").value or ""),
            parsel=str(gate.fields.get("parsel").value or ""),
            parsel_alan_m2=float(gate.fields["parsel_alan_m2"].value),
            taks=float(gate.fields.get("taks").value or 0),
            kaks=float(gate.fields["kaks"].value),
            yencok=float(gate.fields.get("yencok").value or 0),
            kat_adedi=int(gate.fields.get("kat_adedi").value or 0),
        )
        reg = REGIONS[gate.fields["region"].value]
        result = compute_offer(
            parcel, reg,
            float(gate.fields["malik_payi"].value),
            float(gate.fields["brut_katsayi"].value),
            gate.fields["units"].value,
            approvals=gate.events,
        )
        st.session_state.result = result
        st.success("Kesin hesap oluşturuldu.")

if "result" in st.session_state:
    result: OfferResult = st.session_state.result
    st.write(f"**Emsal:** {fmt_tr(result.emsal_alan)} m² | **Brüt:** {fmt_tr(result.brut_alan)} m²")
    st.write(f"**Malik hakkı:** {fmt_tr(result.malik_m2)} m² | **Müteahhit:** {fmt_tr(result.muteahhit_m2)} m²")
    st.dataframe([{
        "Malik": r.malik_adi,
        "Mevcut": f"{r.mevcut_tur} {fmt_tr(r.mevcut_m2)} m²",
        "Hisse": f"%{fmt_tr(r.hisse*100, 1)}",
        "m² Hakkı": fmt_tr(r.malik_m2_hakki),
        "Yeni Slot": f"{r.yeni_slot_id} / kat {r.yeni_kat} / {r.yeni_cephe} / {r.yeni_manzara}",
        "Şerefiye": fmt_tr(r.yeni_katsayi, 3),
        "Yeni m²": fmt_tr(r.yeni_m2_onerisi),
        "m² Farkı": fmt_tr(r.m2_farki),
        "Değer Farkı": fmt_tr(r.deger_farki),
    } for r in result.rows], use_container_width=True)
    md = result_to_markdown(result)
    st.download_button("Markdown Teklif İndir", md, file_name="teklif.md", mime="text/markdown")
    st.download_button("JSON Teklif İndir",
                       json.dumps(asdict(result), ensure_ascii=False, indent=2, default=str),
                       file_name="teklif.json", mime="application/json")
    if result.warnings:
        st.warning("\n".join(result.warnings))
