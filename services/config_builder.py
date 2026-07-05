import json
from typing import Any

from . import mexc as mexc_svc

def build_config(token: dict, account: dict, session: dict,
                 user: dict | None = None,
                 running_count: int | None = None) -> dict:
    base = json.loads(json.dumps(token.get("default_config") or {}))

    base["config_name"] = f"{session.get('account_name', 'session')}_{session.get('_id', '')}"
    base["mexc_domain"] = base.get("mexc_domain", "mexc.co")

    base["accounts"] = [{
        "name": account["name"],
        "web_cookie": account["web_cookie"],
        "mtoken": "",
        "mhash": "",
        "full_cookie_string": "",
        "enabled": True,
    }]

    trading = base.get("trading") or {}
    trading["leverage"] = int(session["leverage"])
    trading["target_balance"] = float(session.get("target_balance") or 0.0)

    # Тестовая торговля: торгуем АБСОЛЮТНЫМ минимумом ($1 → скрипт сам опустится
    # до биржевого минимума / 1 контракта), а в статистике показываем проекцию по
    # реальному max-объёму токена (он снят на сессию как position_max_usd при
    # старте, см. handlers/admin.py). Поэтому здесь зажимаем размер до минимума.
    if session.get("is_test"):
        trading["position_min_usd"] = 1.0
        trading["position_max_usd"] = 1.0
        # Тест-аккаунты торгуют С комиссией намеренно — fee_watch не должен
        # стопать сессию при ненулевой taker/maker.
        trading["ignore_fee"] = True
        # FLIP-прогрев (BTC/ETH на $50–500) к тесту токена отношения не имеет —
        # выключаем, чтобы тест торговал только выбранный токен.
        trading["warmup_enabled"] = False

    if "warmup_enabled" in session:
        trading["warmup_enabled"] = bool(session.get("warmup_enabled"))

    sess_cd = session.get("cooldown_after_stop_sec")
    if sess_cd is not None:
        try:
            cd_val = int(sess_cd)
            if 1 <= cd_val <= 80:
                trading["cooldown_after_stop_sec"] = cd_val
                trading["cooldown_after_stop_max_sec"] = 0.0
        except (TypeError, ValueError):
            pass

    # POS-FREQ вилка должна пережить любую пересборку конфига (возобновление
    # после ребута, apply базы токена и т.п.). Иначе задержка откатывалась бы к
    # базе, лимит снова бил бы, а _pos_freq_fork повторно не накладывал вилку
    # (идемпотентный гард по pos_freq_state) — и сессия добивалась бы до стопа.
    if session.get("pos_freq_state") == "forked":
        lo = float(session.get("pos_freq_bumped_min") or 0)
        hi = float(session.get("pos_freq_bumped_max") or lo)
        if lo > 0:
            if hi <= lo:
                hi = lo + 1
            trading["cooldown_after_fail_sec"] = lo
            trading["cooldown_after_fail_max_sec"] = hi
            trading["cooldown_after_stop_sec"] = lo
            trading["cooldown_after_stop_max_sec"] = hi

    # COIN-M режим: канонично храним линейные символы в default_config, а монетные
    # (XRP_USD / xrpusd_perp) выводим на лету при сборке. Плечо зажимаем до
    # максимально доступного в монетном контракте (если выставлено выше).
    if base.get("coin_m"):
        sym = base.get("symbol") or {}
        base_mexc = sym.get("mexc") or token.get("symbol_mexc", "")
        base_bin = sym.get("binance") or token.get("symbol_binance", "")
        _b, mexc_cm, bin_cm = mexc_svc.coin_m_symbols(base_mexc, base_bin)
        base["symbol"] = {"mexc": mexc_cm, "binance": bin_cm}
        max_lev = int(base.get("coin_m_max_leverage") or 0)
        if max_lev and trading.get("leverage", 0) > max_lev:
            trading["leverage"] = max_lev

    # Динамический максимум объёма (см. dao.token_dynamic_max_*). Перебивает
    # position_max_usd из default_config: solo — если по токену прямо сейчас
    # крутится ≤1 сессия (эта), base — во всех остальных случаях. Если running_count
    # неизвестен (None) — используем base как безопасный дефолт: скоро dyn-max-луп
    # синхронизирует значение с реальным числом сессий. Тесты не трогаем.
    if not session.get("is_test") and bool(token.get("dyn_max_enabled")):
        base_max = token.get("dyn_max_base_usd")
        solo_max = token.get("dyn_max_solo_usd")
        try:
            base_max_f = float(base_max) if base_max is not None else None
        except (TypeError, ValueError):
            base_max_f = None
        try:
            solo_max_f = float(solo_max) if solo_max is not None else None
        except (TypeError, ValueError):
            solo_max_f = None
        if running_count is not None and running_count <= 1 and solo_max_f is not None:
            eff_max = solo_max_f
        elif base_max_f is not None:
            eff_max = base_max_f
        elif solo_max_f is not None:
            eff_max = solo_max_f
        else:
            eff_max = None
        if eff_max is not None and eff_max > 0:
            trading["position_max_usd"] = eff_max
            # Держим инвариант min ≤ max: если новый max меньше текущего
            # position_min_usd, opускаем и min — иначе elif-ветвь клампа в alta
            # (pos_usd < position_min_usd) вернёт pos_usd в старый min > нового max.
            try:
                cur_min = float(trading.get("position_min_usd") or 0)
            except (TypeError, ValueError):
                cur_min = 0.0
            if cur_min > eff_max:
                trading["position_min_usd"] = eff_max

    base["trading"] = trading

    return base

def to_json(cfg: dict) -> str:
    return json.dumps(cfg, indent=2, ensure_ascii=False)


def session_delay_vilka(session: dict, token: dict | None) -> tuple[float, float]:
    """Текущая вилка задержки между сделками (cooldown_after_stop) для сессии:
    POS-FREQ вилка, если сессия сейчас на ней, иначе базовая из конфига токена
    с учётом персонального оверрайда. Возвращает (lo, hi) в секундах."""
    if session.get("pos_freq_state") == "forked":
        lo = float(session.get("pos_freq_bumped_min") or 0)
        hi = float(session.get("pos_freq_bumped_max") or lo)
        return lo, hi
    tr = ((token or {}).get("default_config") or {}).get("trading") or {}
    lo = float(tr.get("cooldown_after_stop_sec") or 0)
    hi = float(tr.get("cooldown_after_stop_max_sec") or 0)
    # Персональный оверрайд сессии (1..80) фиксирует задержку без вилки.
    sess_cd = session.get("cooldown_after_stop_sec")
    if sess_cd is not None:
        try:
            cd = int(sess_cd)
            if 1 <= cd <= 80:
                lo, hi = float(cd), 0.0
        except (TypeError, ValueError):
            pass
    return lo, hi


def session_avg_delay(session: dict, token: dict | None) -> float:
    """Среднее значение текущей вилки задержки (середина диапазона)."""
    lo, hi = session_delay_vilka(session, token)
    return (lo + hi) / 2 if hi > lo else lo
