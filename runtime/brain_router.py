"""로컬(Ollama) 기본 + API 선택형 라우터 + 일일 비용/호출 상한 + HTTP 404 모델 미설치 구분 (Bug #4 fixed)."""
import datetime
import os
import re
import time
from typing import Any, Dict, List, Tuple

import httpx

VALID_EMOTIONS = {"neutral", "happy", "shy", "surprised", "sad", "angry", "singing"}
_LAST_API_CALL_TS: Dict[str, float] = {}


def extract_emotion(raw_text: str) -> Tuple[str, str]:
    match = re.search(r"\[emotion\s*:\s*([a-zA-Z]+)\]", raw_text)
    emotion = "neutral"
    if match:
        cand = match.group(1).lower()
        if cand in VALID_EMOTIONS:
            emotion = cand
    clean = re.sub(r"\[emotion\s*:\s*[a-zA-Z]+\]", "", raw_text).strip()
    return emotion, clean


def apply_safety_filter(text: str, forbidden: List[str]) -> Tuple[str, bool]:
    filtered = text
    blocked = False
    for word in forbidden:
        w = (word or "").strip()
        if w and w in filtered:
            filtered = filtered.replace(w, "○○")
            blocked = True
    return filtered, blocked


def _build_system_prompt(
    character: Dict[str, Any],
    memory: Dict[str, Any],
    knowledge_docs: List[Dict[str, Any]] | None = None,
) -> str:
    name = character.get("display_name", "캐릭터")
    persona = character.get("persona_prompt", "")
    style = character.get("speech_style", "해요체, 1~2문장")
    rules = character.get("safety_rules", "")
    summary = memory.get("summary", "")

    parts = [
        f"너는 AI 버튜버/에이전트 '{name}'이다.",
        f"말투 규칙: {style}",
        "답변 맨 앞에 반드시 감정 태그 하나를 붙인다. 사용 가능: [emotion:neutral], [emotion:happy], [emotion:shy], [emotion:surprised], [emotion:sad], [emotion:angry], [emotion:singing]",
    ]
    if persona:
        parts.append(f"성격/역할: {persona}")
    if rules:
        parts.append(f"안전/금지 규칙: {rules}")
    if summary:
        parts.append(f"대화 기억 요약: {summary}")
    if knowledge_docs:
        snippets: List[str] = []
        for doc in knowledge_docs[:6]:
            title = str(doc.get("title") or "문서").strip()
            body = str(doc.get("content") or "").strip()
            if body:
                snippets.append(f"[{title}] {body[:500]}")
        if snippets:
            parts.append("참고 지식 문서:\n" + "\n".join(snippets))
    return "\n".join(parts)


def _offline_reply(user_text: str, character: Dict[str, Any]) -> str:
    name = character.get("display_name", "아키")
    t = user_text.strip()
    if any(k in t for k in ["안녕", "하이", "반가", "헬로"]):
        return f"[emotion:happy] 안녕하세요! {name}예요. 목소리랑 입 모양이 잘 맞는지 같이 확인해 볼까요?"
    if any(k in t for k in ["노래", "불러", "곡"]):
        return f"[emotion:singing] 오늘의 한 곡을 고르는 중이에요. 아 에 이 오 우— 입 모양 테스트도 같이 해 볼게요!"
    if any(k in t for k in ["귀엽", "예쁘", "고마", "좋아"]):
        return f"[emotion:shy] 어머, 그렇게 말씀해 주시니 조금 부끄러워요. 감사해요!"
    if any(k in t for k in ["놀랐", "헐", "진짜", "대박"]):
        return f"[emotion:surprised] 앗, 정말요? 저 지금 깜짝 놀랐어요!"
    if any(k in t for k in ["슬퍼", "힘들", "피곤", "우울"]):
        return f"[emotion:sad] 오늘 많이 지치셨군요... 잠깐 쉬어 가셔도 괜찮아요."
    if any(k in t for k in ["화나", "짜증"]):
        return f"[emotion:angry] 그건 정말 속상한 일이네요. 잠깐 숨을 골라 볼까요?"
    return f"[emotion:happy] '{t}'라고 말씀해 주셨군요! 지금은 오프라인 테스트 모드로 답하고 있어요."


def _needs_escalation(user_text: str) -> bool:
    hard_hints = ["전략", "분석", "비교", "코드", "설명해", "이유", "계획", "공략"]
    return len(user_text) >= 60 or any(h in user_text for h in hard_hints)


async def generate_reply(user_text: str, pack: Dict[str, Any], force_no_api: bool = False) -> Dict[str, Any]:
    t0 = time.perf_counter()
    pack_id = pack.get("id", "aki")
    character = pack.get("character", {})
    brain = pack.get("brain", {})
    memory = pack.get("memory", {})
    knowledge_docs = pack.get("knowledge_docs") if isinstance(pack.get("knowledge_docs"), list) else None
    provider = brain.get("provider", "ollama")

    today = datetime.date.today().isoformat()
    usage = dict(brain.get("daily_usage") or {})
    if usage.get("date") != today:
        usage = {"date": today, "api_calls": 0, "estimated_cost_usd": 0.0}

    daily_call_limit = int(brain.get("daily_call_limit", 50))
    daily_cost_limit = float(brain.get("daily_cost_limit_usd", 0.50))
    min_interval = float(brain.get("min_interval_sec", 2.0))
    est_cost_per_call = float(brain.get("estimated_cost_per_call_usd", 0.002))

    api_key_env = str(brain.get("api_key_env") or "VTUBER_API_KEY").strip() or "VTUBER_API_KEY"
    api_key = (os.environ.get(api_key_env) or os.environ.get("VTUBER_API_KEY") or brain.get("api_key") or "").strip()

    sys_prompt = _build_system_prompt(character, memory, knowledge_docs=knowledge_docs)
    history = (memory.get("history") or [])[-8:]
    messages = [{"role": "system", "content": sys_prompt}]
    for item in history:
        if item.get("role") in {"user", "assistant"} and item.get("content"):
            messages.append({"role": item["role"], "content": item["content"]})
    messages.append({"role": "user", "content": user_text})

    used_engine = "offline-local"
    raw_reply = ""
    fallback_notice = ""

    want_api = False
    if not force_no_api and os.environ.get("VTUBER_NO_API") != "1":
        if provider == "api":
            want_api = True
        elif provider == "hybrid" and api_key and _needs_escalation(user_text):
            want_api = True

    if want_api:
        now_ts = time.time()
        last_ts = _LAST_API_CALL_TS.get(pack_id, 0.0)
        if not api_key:
            fallback_notice = "API 키가 없어 로컬/오프라인 모드로 동작합니다."
        elif usage["api_calls"] >= daily_call_limit or usage["estimated_cost_usd"] >= daily_cost_limit:
            fallback_notice = (
                f"하루 API 상한({daily_call_limit}회 / ${daily_cost_limit:.2f})에 도달해 "
                "로컬 모드로 자동 전환했습니다."
            )
        elif (now_ts - last_ts) < min_interval:
            fallback_notice = f"API 호출 간격 제한({min_interval}초)으로 로컬 모드로 처리했습니다."
        else:
            try:
                base_url = (brain.get("api_base_url") or "https://generativelanguage.googleapis.com/v1beta/openai").rstrip("/")
                model = brain.get("api_model") or "gemini-2.0-flash"
                async with httpx.AsyncClient(timeout=20.0) as client:
                    resp = await client.post(
                        f"{base_url}/chat/completions",
                        headers={"Authorization": f"Bearer {api_key}"},
                        json={
                            "model": model,
                            "messages": messages,
                            "temperature": float(brain.get("temperature", 0.7)),
                            "max_tokens": 160,
                        },
                    )
                    resp.raise_for_status()
                    data = resp.json()
                    raw_reply = data["choices"][0]["message"]["content"]
                    usage["api_calls"] += 1
                    usage["estimated_cost_usd"] = round(usage["estimated_cost_usd"] + est_cost_per_call, 4)
                    _LAST_API_CALL_TS[pack_id] = now_ts
                    used_engine = f"api:{model}"
            except httpx.TimeoutException:
                fallback_notice = "외부 API 응답 시간 초과로 로컬 모드로 자동 전환했습니다."
            except httpx.HTTPStatusError as exc:
                fallback_notice = f"외부 API HTTP 오류({exc.response.status_code})로 로컬 모드로 자동 전환했습니다."
            except Exception as exc:
                fallback_notice = f"API 호출 실패({exc.__class__.__name__})로 로컬 모드로 자동 전환했습니다."

    if not raw_reply and provider in {"ollama", "hybrid", "api"}:
        ollama_url = (brain.get("ollama_url") or "http://127.0.0.1:11434").rstrip("/")
        ollama_model = brain.get("model") or "qwen2.5:7b"
        try:
            async with httpx.AsyncClient(timeout=18.0) as client:
                resp = await client.post(
                    f"{ollama_url}/api/chat",
                    json={
                        "model": ollama_model,
                        "messages": messages,
                        "stream": False,
                        "options": {"num_predict": 140},
                    },
                )
                resp.raise_for_status()
                data = resp.json()
                raw_reply = data.get("message", {}).get("content", "")
                used_engine = f"ollama:{ollama_model}"
        except httpx.TimeoutException:
            if not fallback_notice:
                fallback_notice = (
                    f"로컬 Ollama({ollama_model}) 응답 시간 초과 — 모델 로딩 중일 수 있습니다. "
                    "(오프라인 응답으로 대체)"
                )
        except httpx.HTTPStatusError as exc:
            if not fallback_notice:
                if exc.response.status_code == 404:
                    fallback_notice = (
                        f"로컬 Ollama 모델 미설치('{ollama_model}') — "
                        f"터미널에서 'ollama pull {ollama_model}' 실행 필요 (오프라인 응답으로 대체)"
                    )
                else:
                    fallback_notice = (
                        f"로컬 Ollama HTTP 오류({exc.response.status_code}) — 오프라인 응답으로 대체했습니다."
                    )
        except Exception:
            if not fallback_notice:
                fallback_notice = (
                    "로컬 Ollama 서버 미연결 — https://ollama.com 설치 및 실행 후 "
                    f"'ollama pull {ollama_model}'을 실행하세요. (오프라인 응답으로 대체)"
                )

    if not raw_reply:
        raw_reply = _offline_reply(user_text, character)
        used_engine = "offline-local"

    emotion, clean_text = extract_emotion(raw_reply)
    forbidden = character.get("forbidden") or []
    if isinstance(forbidden, str):
        forbidden = [w.strip() for w in forbidden.split(",") if w.strip()]
    safe_text, was_filtered = apply_safety_filter(clean_text, forbidden)

    elapsed_ms = int((time.perf_counter() - t0) * 1000)
    return {
        "reply": safe_text,
        "emotion": emotion,
        "engine": used_engine,
        "filtered": was_filtered,
        "notice": fallback_notice,
        "daily_usage": usage,
        "latency_ms": elapsed_ms,
    }


async def check_ollama(ollama_url: str = "http://127.0.0.1:11434") -> Dict[str, Any]:
    try:
        async with httpx.AsyncClient(timeout=2.5) as client:
            resp = await client.get(f"{ollama_url.rstrip('/')}/api/tags")
            resp.raise_for_status()
            models = [m.get("name", "") for m in resp.json().get("models", [])]
            return {"connected": True, "models": models}
    except Exception:
        return {"connected": False, "models": []}
