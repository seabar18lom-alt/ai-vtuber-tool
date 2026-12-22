"""한국어 자모(중성 모음) 분석 기반 아/이/우/에/오 입 싱크 시퀀스 생성기 (Bug #6: 실제 오디오 길이 스케일링 지원)."""
from typing import Dict, List, Optional

HANGUL_BASE = 0xAC00
HANGUL_END = 0xD7A3
JUNGSUNG = [
    "ㅏ", "ㅐ", "ㅑ", "ㅒ", "ㅓ", "ㅔ", "ㅕ", "ㅖ",
    "ㅗ", "ㅘ", "ㅙ", "ㅚ", "ㅛ", "ㅜ", "ㅝ", "ㅞ",
    "ㅟ", "ㅠ", "ㅡ", "ㅢ", "ㅣ"
]

VOWEL_TO_VISEME = {
    "ㅏ": "A", "ㅑ": "A", "ㅘ": "A",
    "ㅣ": "I", "ㅟ": "I",
    "ㅜ": "U", "ㅠ": "U", "ㅝ": "U", "ㅡ": "U",
    "ㅐ": "E", "ㅒ": "E", "ㅔ": "E", "ㅖ": "E", "ㅢ": "E", "ㅞ": "E",
    "ㅗ": "O", "ㅛ": "O", "ㅚ": "O", "ㅓ": "O", "ㅕ": "O",
}

LATIN_TO_VISEME = {"a": "A", "e": "E", "i": "I", "o": "O", "u": "U", "y": "I"}


def text_to_visemes(
    text: str,
    speech_rate: float = 1.0,
    target_duration_ms: Optional[int] = None,
) -> List[Dict]:
    """
    각 음절의 모음을 A/I/U/E/O/X(닫힘) 비젬과 지속시간(ms) + 정규화 타임라인(start_ratio, end_ratio)으로 변환합니다.
    target_duration_ms가 주어지면 실제 오디오 길이에 정확히 맞춰 스케일링합니다.
    """
    rate = max(0.5, min(2.0, float(speech_rate or 1.0)))
    # Calibrated default ~180ms/syllable for Korean TTS when audio duration is unknown
    base_ms = int(180 / rate)
    seq: List[Dict] = []

    for ch in text:
        code = ord(ch)
        if HANGUL_BASE <= code <= HANGUL_END:
            jung = JUNGSUNG[((code - HANGUL_BASE) // 28) % 21]
            vis = VOWEL_TO_VISEME.get(jung, "A")
            seq.append({"viseme": vis, "duration_ms": base_ms, "char": ch})
        elif ch.lower() in LATIN_TO_VISEME:
            seq.append({"viseme": LATIN_TO_VISEME[ch.lower()], "duration_ms": int(base_ms * 0.7), "char": ch})
        elif ch in ".,!?…~\n":
            seq.append({"viseme": "X", "duration_ms": int(260 / rate), "char": ch})
        elif ch == " ":
            seq.append({"viseme": "X", "duration_ms": int(85 / rate), "char": ch})
        elif ch.isalnum():
            seq.append({"viseme": "E", "duration_ms": int(base_ms * 0.6), "char": ch})

    seq.append({"viseme": "X", "duration_ms": 120, "char": ""})
    return scale_visemes_to_duration(seq, target_duration_ms)


def scale_visemes_to_duration(visemes: List[Dict], target_duration_ms: Optional[int] = None) -> List[Dict]:
    if not visemes:
        return []
    raw_total = max(1, sum(int(v.get("duration_ms", 100)) for v in visemes))
    scale = (float(target_duration_ms) / raw_total) if (target_duration_ms and target_duration_ms > 0) else 1.0

    scaled: List[Dict] = []
    cursor = 0.0
    final_total = max(1.0, raw_total * scale)
    for v in visemes:
        dur = max(20, int(round(int(v.get("duration_ms", 100)) * scale)))
        start_ratio = min(1.0, cursor / final_total)
        cursor += dur
        end_ratio = min(1.0, cursor / final_total)
        scaled.append({
            "viseme": v["viseme"],
            "duration_ms": dur,
            "char": v.get("char", ""),
            "start_ratio": round(start_ratio, 4),
            "end_ratio": round(end_ratio, 4),
        })
    return scaled
