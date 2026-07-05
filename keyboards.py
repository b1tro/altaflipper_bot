from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from .i18n import t

def kb_dismiss() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="OK ✅", callback_data="dismiss"),
    ]])

def kb_finished_broadcast() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="OK ✅", callback_data="dismiss")],
        [InlineKeyboardButton(text="🔕 Больше не уведомлять об этом",
                              callback_data="mute_finished_others")],
    ])

def kb_hot_token_broadcast(lang: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text=t(lang, "hot_token_btn_stats"),
                                 callback_data="hot_open_stats"),
            InlineKeyboardButton(text=t(lang, "hot_token_btn_choose"),
                                 callback_data="hot_open_choose"),
        ],
        [InlineKeyboardButton(text=t(lang, "hot_token_btn_mute"),
                              callback_data="mute_hot_token")],
    ])

def kb_languages() -> InlineKeyboardMarkup:
    rows = [[
        InlineKeyboardButton(text=t("ru", "lang_name"), callback_data="lang:ru"),
        InlineKeyboardButton(text=t("uk", "lang_name"), callback_data="lang:uk"),
        InlineKeyboardButton(text=t("en", "lang_name"), callback_data="lang:en"),
    ]]
    return InlineKeyboardMarkup(inline_keyboard=rows)

def kb_approval(user_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅", callback_data=f"approve:{user_id}"),
        InlineKeyboardButton(text="❌", callback_data=f"decline:{user_id}"),
    ]])

def kb_main(lang: str, is_admin: bool) -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(text=t(lang, "btn_start_trading"), callback_data="start_trade")],
        [
            InlineKeyboardButton(text=t(lang, "btn_profile"), callback_data="profile"),
            InlineKeyboardButton(text=t(lang, "btn_active_sessions"), callback_data="sessions"),
        ],
        [
            InlineKeyboardButton(text=t(lang, "btn_deposit"), callback_data="deposit"),
            InlineKeyboardButton(text=t(lang, "btn_how_it_works"), callback_data="how_it_works"),
        ],
        [InlineKeyboardButton(text=t(lang, "btn_stats"), callback_data="stats")],
    ]
    if is_admin:
        rows.append([InlineKeyboardButton(text=t(lang, "btn_admin"), callback_data="admin")])
    return InlineKeyboardMarkup(inline_keyboard=rows)

def kb_profile(lang: str, show_withdraw_from_account: bool = False) -> InlineKeyboardMarkup:
    row1 = [InlineKeyboardButton(text=t(lang, "btn_my_accounts"), callback_data="accounts")]
    if show_withdraw_from_account:
        row1.append(InlineKeyboardButton(
            text=t(lang, "btn_withdraw_from_account"),
            callback_data="wfa_start",
        ))
    rows = [
        row1,
        [
            InlineKeyboardButton(text=t(lang, "btn_referrals"), callback_data="referrals"),
            InlineKeyboardButton(text=t(lang, "btn_notifications"), callback_data="notifications"),
        ],
        [
            InlineKeyboardButton(text=t(lang, "btn_withdraw"), callback_data="withdraw"),
            InlineKeyboardButton(text=t(lang, "btn_coupon"), callback_data="coupon_activate"),
        ],
        [InlineKeyboardButton(text=t(lang, "btn_change_language"), callback_data="language")],
        [InlineKeyboardButton(text=t(lang, "btn_back"), callback_data="back_main")],
    ]
    return InlineKeyboardMarkup(inline_keyboard=rows)

def kb_wfa_accounts(lang: str, accounts: list[dict],
                    balances: dict[int, float]) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for a in accounts:
        idx = int(a["idx"])
        name = (a.get("name") or f"#{idx}").strip()
        bal = balances.get(idx, -1.0)
        bal_str = "—" if bal is None or bal < 0 else f"${bal:.2f}"
        label = f"{name} — {bal_str}"
        if len(label) > 60:
            label = label[:57] + "…"
        rows.append([InlineKeyboardButton(
            text=label, callback_data=f"wfa_pick:{idx}",
        )])
    rows.append([InlineKeyboardButton(text=t(lang, "btn_back"), callback_data="profile")])
    return InlineKeyboardMarkup(inline_keyboard=rows)

def kb_wfa_cancel(lang: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text=t(lang, "btn_cancel"), callback_data="profile"),
    ]])

def kb_wfa_wallets(lang: str, wallets: list[dict]) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for i, w in enumerate(wallets):
        addr = (w.get("address") or "").strip()
        if not addr:
            continue
        note = (w.get("note") or "").strip()
        short_addr = f"{addr[:6]}…{addr[-4:]}" if len(addr) > 14 else addr
        label = f"{note} • {short_addr}" if note else short_addr
        if len(label) > 60:
            label = label[:57] + "…"
        rows.append([InlineKeyboardButton(
            text=label, callback_data=f"wfa_wallet:{i}",
        )])
    rows.append([InlineKeyboardButton(text=t(lang, "btn_cancel"), callback_data="profile")])
    return InlineKeyboardMarkup(inline_keyboard=rows)

def kb_wfa_confirm(lang: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text=t(lang, "btn_confirm"), callback_data="wfa_go"),
        InlineKeyboardButton(text=t(lang, "btn_cancel"), callback_data="profile"),
    ]])

def kb_wfa_done(lang: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text=t(lang, "btn_back"), callback_data="profile"),
    ]])

def kb_how_it_works(lang: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=t(lang, "btn_support"), callback_data="support")],
        [InlineKeyboardButton(text=t(lang, "btn_back"), callback_data="back_main")],
    ])

def kb_withdraw_choose(lang: str, main_amount: float, ref_amount: float,
                        main_enabled: bool, ref_enabled: bool) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if main_enabled:
        rows.append([InlineKeyboardButton(
            text=t(lang, "btn_withdraw_main", amount=f"{main_amount:.2f}"),
            callback_data="withdraw_main",
        )])
    if ref_enabled:
        rows.append([InlineKeyboardButton(
            text=t(lang, "btn_withdraw_ref", amount=f"{ref_amount:.2f}"),
            callback_data="ref_withdraw",
        )])
    rows.append([InlineKeyboardButton(text=t(lang, "btn_back"), callback_data="profile")])
    return InlineKeyboardMarkup(inline_keyboard=rows)

def kb_back_profile(lang: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text=t(lang, "btn_back"), callback_data="profile"),
    ]])

def kb_withdraw_main_confirm(lang: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text=t(lang, "btn_confirm"), callback_data="withdraw_main_go"),
        InlineKeyboardButton(text=t(lang, "btn_cancel"), callback_data="withdraw"),
    ]])

def kb_main_payout_decision(payout_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ Выплачено",
                             callback_data=f"main_pay_paid:{payout_id}"),
        InlineKeyboardButton(text="❌ Отклонить",
                             callback_data=f"main_pay_decl:{payout_id}"),
    ]])

def kb_broadcast_ask(lang: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text=t(lang, "btn_cancel"), callback_data="admin"),
    ]])

def kb_broadcast_confirm(lang: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text=t(lang, "btn_broadcast_send"), callback_data="adm_bc_go"),
        InlineKeyboardButton(text=t(lang, "btn_cancel"), callback_data="admin"),
    ]])

def kb_back(lang: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text=t(lang, "btn_back"), callback_data="back_main"),
    ]])

def kb_stats(lang: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=t(lang, "btn_refresh"),
                              callback_data="stats")],
        [InlineKeyboardButton(text=t(lang, "btn_back"),
                              callback_data="back_main")],
    ])

def kb_topup_or_back(lang: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="💸 Пополнить депозит",
                              callback_data="deposit")],
        [InlineKeyboardButton(text=t(lang, "btn_back"),
                              callback_data="back_main")],
    ])

def kb_back_to_language(lang: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text=t(lang, "btn_back_to_language"),
                             callback_data="back_to_language"),
    ]])

def kb_continue_to_main(lang: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text=t(lang, "btn_continue"),
                             callback_data="continue_to_main"),
    ]])

def kb_referrals(lang: str, can_withdraw: bool) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if can_withdraw:
        rows.append([InlineKeyboardButton(text=t(lang, "btn_ref_withdraw"),
                                          callback_data="ref_withdraw")])
    rows.append([InlineKeyboardButton(text=t(lang, "btn_ref_invitees"),
                                       callback_data="ref_invitees")])
    rows.append([InlineKeyboardButton(text=t(lang, "btn_ref_set_channel"),
                                       callback_data="ref_set_channel")])
    rows.append([InlineKeyboardButton(text=t(lang, "btn_ref_set_warmup"),
                                       callback_data="ref_set_warmup")])
    rows.append([InlineKeyboardButton(text=t(lang, "btn_back"),
                                       callback_data="profile")])
    return InlineKeyboardMarkup(inline_keyboard=rows)

def kb_ref_payout_decision(payout_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ Выплачено",
                             callback_data=f"ref_pay_paid:{payout_id}"),
        InlineKeyboardButton(text="❌ Отклонить",
                             callback_data=f"ref_pay_decl:{payout_id}"),
    ]])

def kb_back_admin(lang: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text=t(lang, "btn_back"), callback_data="admin"),
    ]])

def kb_admin_servers(lang: str, servers: list[dict], start_index: int = 0,
                     page: int = 0, pages: int = 1,
                     has_servers: bool = True) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for i, srv in enumerate(servers, start=start_index + 1):
        host = srv["host"]
        enabled = srv.get("enabled", True)
        toggle_text = "🚫" if enabled else "✅"
        edit_label = f"✏️ #{i}" if enabled else f"💤 #{i}"
        # Один сервер — одна компактная строка: правка/ребут/логи/установка/тоггл.
        rows.append([
            InlineKeyboardButton(text=edit_label, callback_data=f"adm_srv_edit:{host}"),
            InlineKeyboardButton(text="🔄", callback_data=f"adm_srv_reboot:{host}"),
            InlineKeyboardButton(text="📜", callback_data=f"adm_srv_logs:{host}"),
            InlineKeyboardButton(text="🔧", callback_data=f"adm_srv_install:{host}"),
            InlineKeyboardButton(text=toggle_text, callback_data=f"adm_srv_toggle:{host}"),
        ])
    # Навигация по страницам.
    if pages > 1:
        nav: list[InlineKeyboardButton] = []
        if page > 0:
            nav.append(InlineKeyboardButton(text="◀️", callback_data=f"adm_servers_pg:{page - 1}"))
        nav.append(InlineKeyboardButton(text=f"{page + 1}/{pages}",
                                        callback_data=f"adm_servers_pg:{page}"))
        if page < pages - 1:
            nav.append(InlineKeyboardButton(text="▶️", callback_data=f"adm_servers_pg:{page + 1}"))
        rows.append(nav)
    rows.append([InlineKeyboardButton(text="🔄 Обновить статус", callback_data="adm_servers_refresh")])
    if has_servers:
        rows.append([
            InlineKeyboardButton(text="🔄 Ребут ВСЕХ", callback_data="adm_srv_reboot_all"),
            InlineKeyboardButton(text="♻️ Перезапуск сессий", callback_data="adm_sessions_restart"),
        ])
    rows.append([InlineKeyboardButton(text="🧹 Вернуть зависшие сессии в очередь",
                                      callback_data="adm_srv_reconcile")])
    rows.append([InlineKeyboardButton(text=t(lang, "btn_back"), callback_data="admin")])
    return InlineKeyboardMarkup(inline_keyboard=rows)

def kb_admin_scripts(lang: str, all_present: bool) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = [
        [InlineKeyboardButton(text="📎 Заменить altaflipper.py",
                              callback_data="adm_script_replace:altaflipper.py")],
        [InlineKeyboardButton(text="📎 Заменить mexc_private_ws.py",
                              callback_data="adm_script_replace:mexc_private_ws.py")],
        [InlineKeyboardButton(text="📎 Заменить requirements.txt",
                              callback_data="adm_script_replace:requirements.txt")],
    ]
    if all_present:
        rows.append([InlineKeyboardButton(text="🔄 Синхронизировать все серверы",
                                          callback_data="adm_scripts_sync")])
        rows.append([InlineKeyboardButton(text="🔧 Полная установка на все серверы",
                                          callback_data="adm_scripts_install_all")])
    rows.append([InlineKeyboardButton(text="🪙 Скрипты Биток", callback_data="bk_main")])
    rows.append([InlineKeyboardButton(text=t(lang, "btn_back"), callback_data="admin")])
    return InlineKeyboardMarkup(inline_keyboard=rows)

def kb_confirm_action(yes_data: str, no_data: str, lang: str,
                      yes_text: str = "✅ Подтвердить") -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text=yes_text, callback_data=yes_data),
        InlineKeyboardButton(text=t(lang, "btn_cancel"), callback_data=no_data),
    ]])

def kb_back_scripts(lang: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text=t(lang, "btn_back"), callback_data="adm_scripts"),
    ]])

def kb_confirm(yes_data: str, no_data: str, lang: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ Да", callback_data=yes_data),
        InlineKeyboardButton(text=t(lang, "btn_cancel"), callback_data=no_data),
    ]])

def kb_accounts(lang: str, accounts: list[dict]) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for a in accounts:
        n = a["idx"]
        rows.append([
            InlineKeyboardButton(text=f"🔄 #{n}", callback_data=f"acc_refresh:{n}"),
            InlineKeyboardButton(text=f"✏️ #{n}", callback_data=f"acc_edit:{n}"),
            InlineKeyboardButton(text=f"🗑 #{n}", callback_data=f"acc_del:{n}"),
        ])
    rows.append([InlineKeyboardButton(text=t(lang, "btn_add_account"), callback_data="acc_add")])
    rows.append([InlineKeyboardButton(text=t(lang, "btn_back"), callback_data="profile")])
    return InlineKeyboardMarkup(inline_keyboard=rows)

def kb_add_account(lang: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=t(lang, "btn_where_to_get_token"), callback_data="instruction")],
        [InlineKeyboardButton(text=t(lang, "btn_cancel"), callback_data="accounts")],
    ])

def kb_notifications(lang: str, enabled: bool,
                     finished_others: bool = True,
                     ref_notify: bool = True,
                     ref_notify_min: float = 0.0) -> InlineKeyboardMarkup:
    main_btn = InlineKeyboardButton(
        text=t(lang, "btn_notif_off" if enabled else "btn_notif_on"),
        callback_data="notif_toggle",
    )
    fin_btn = InlineKeyboardButton(
        text=("🔕 Выключить уведомления о чужих сессиях"
              if finished_others
              else "🔔 Включить уведомления о чужих сессиях"),
        callback_data="notif_finished_others_toggle",
    )
    ref_btn = InlineKeyboardButton(
        text=("🔕 Выключить уведомления о реф-начислениях"
              if ref_notify
              else "🔔 Включить уведомления о реф-начислениях"),
        callback_data="ref_notify_toggle",
    )
    ref_min_btn = InlineKeyboardButton(
        text=f"💵 Мин. сумма реф-уведомления: ${ref_notify_min:.2f}",
        callback_data="ref_notify_min",
    )
    return InlineKeyboardMarkup(inline_keyboard=[
        [main_btn],
        [fin_btn],
        [ref_btn],
        [ref_min_btn],
        [InlineKeyboardButton(text=t(lang, "btn_back"), callback_data="profile")],
    ])

def kb_pick_account(lang: str, accounts: list[dict]) -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(text=f"#{a['idx']} {a['name']} (${a['balance']:.2f})",
                              callback_data=f"st_acc:{a['idx']}")]
        for a in accounts
    ]
    rows.append([InlineKeyboardButton(text=t(lang, "btn_add_account"), callback_data="acc_add")])
    rows.append([InlineKeyboardButton(text=t(lang, "btn_cancel"), callback_data="back_main")])
    return InlineKeyboardMarkup(inline_keyboard=rows)

def kb_btc_info_ok(lang: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="ОК ✅", callback_data="st_btc_ok"),
    ]])

def kb_start_no_accounts(lang: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=t(lang, "btn_add_account"), callback_data="acc_add")],
        [InlineKeyboardButton(text=t(lang, "btn_back"), callback_data="back_main")],
    ])

def kb_pick_token(lang: str, tokens_with_load: list[tuple[dict, str]],
                  help_url: str = "") -> InlineKeyboardMarkup:
    rows = []
    for tok, badge in tokens_with_load:
        rows.append([InlineKeyboardButton(
            text=f"{tok['symbol_mexc']} — {badge}",
            callback_data=f"st_tok:{tok['symbol_mexc']}"
        )])
    if help_url:
        rows.append([InlineKeyboardButton(text="❓ Что выбрать", url=help_url)])
    rows.append([InlineKeyboardButton(text=t(lang, "btn_cancel"), callback_data="back_main")])
    return InlineKeyboardMarkup(inline_keyboard=rows)

def kb_pick_target_type(lang: str, prefix: str = "st") -> InlineKeyboardMarkup:
    
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="💰 По балансу",
                                 callback_data=f"{prefix}_ttype:balance"),
            InlineKeyboardButton(text="🔁 По сделкам",
                                 callback_data=f"{prefix}_ttype:trades"),
        ],
        [InlineKeyboardButton(text=t(lang, "btn_cancel"), callback_data="back_main")],
    ])

def kb_pick_trade_kind(lang: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="₿ Биткоин", callback_data="st_kind:btc")],
        [InlineKeyboardButton(text="🪙 Другие токены", callback_data="st_kind:alt")],
        [InlineKeyboardButton(text=t(lang, "btn_cancel"), callback_data="back_main")],
    ])

def kb_confirm_start(lang: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text=t(lang, "btn_confirm"), callback_data="st_go"),
        InlineKeyboardButton(text=t(lang, "btn_cancel"), callback_data="back_main"),
    ]])

def kb_confirm_warmup(lang: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=t(lang, "start_warmup_confirm_btn"),
                              callback_data="st_go_confirm")],
        [InlineKeyboardButton(text=t(lang, "btn_cancel"),
                              callback_data="back_main")],
    ])

def kb_ask_session_delay(lang: str, recommended: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=f"✅ Рекомендуемое ({recommended} сек)",
                              callback_data="st_delay_default")],
        [InlineKeyboardButton(text=t(lang, "btn_cancel"),
                              callback_data="back_main")],
    ])

def kb_ask_account_warmup(lang: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔥 Прогревать (рекомендуется)",
                              callback_data="st_warmup_yes")],
        [InlineKeyboardButton(text="🚫 Я уже прогрел",
                              callback_data="st_warmup_no")],
        [InlineKeyboardButton(text=t(lang, "btn_cancel"),
                              callback_data="back_main")],
    ])

def kb_admin_tokens(lang: str, tokens: list[dict]) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for tok in tokens:
        sym = tok["symbol_mexc"]
        status = "on" if tok.get("enabled") else "off"
        rows.append([InlineKeyboardButton(
            text=f"👁 {sym} ({status})",
            callback_data=f"adm_tok_view:{sym}",
        )])
    rows.append([InlineKeyboardButton(text="📎 Загрузить config.json", callback_data="adm_tok_upload")])
    rows.append([InlineKeyboardButton(text=t(lang, "btn_back"), callback_data="admin")])
    return InlineKeyboardMarkup(inline_keyboard=rows)

def kb_back_admin_tokens(lang: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text=t(lang, "btn_back"), callback_data="adm_tokens"),
    ]])

# ── Тестовая торговля ─────────────────────────────────────────────────────
def kb_admin_test(lang: str, accounts: list[dict]) -> InlineKeyboardMarkup:
    """Главный экран: список тест-аккаунтов (кнопка → карточка) + действия."""
    rows: list[list[InlineKeyboardButton]] = []
    for acc in accounts:
        idx = acc["idx"]
        trading = acc.get("status") == "trading"
        dot = "🟢" if trading else "⚪️"
        sym = acc.get("symbol_mexc") or "—"
        rows.append([InlineKeyboardButton(
            text=f"{dot} {acc.get('name', '?')} · {sym}",
            callback_data=f"adm_test_acc:{idx}",
        )])
    rows.append([
        InlineKeyboardButton(text="➕ Добавить", callback_data="adm_test_add"),
        InlineKeyboardButton(text="📈 Токены $/ч", callback_data="adm_test_tok:24h"),
    ])
    rows.append([
        InlineKeyboardButton(text="🔄 Обновить", callback_data="adm_test"),
        InlineKeyboardButton(text=t(lang, "btn_back"), callback_data="admin"),
    ])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def kb_admin_test_account(lang: str, acc: dict) -> InlineKeyboardMarkup:
    """Карточка тест-аккаунта: старт/стоп, правка, удаление."""
    idx = acc["idx"]
    trading = acc.get("status") == "trading"
    rows: list[list[InlineKeyboardButton]] = []
    if trading:
        rows.append([
            InlineKeyboardButton(text="⏸ Стоп", callback_data=f"adm_test_stop:{idx}"),
            InlineKeyboardButton(text="🔄 Перезапуск", callback_data=f"adm_test_restart:{idx}"),
        ])
    else:
        rows.append([InlineKeyboardButton(text="▶️ Старт", callback_data=f"adm_test_start:{idx}")])
    # Логи доступны всегда (для активной сессии — рантайм, для остановленной —
    # хвост последнего лога, если сервер его ещё хранит).
    rows.append([InlineKeyboardButton(text="📄 Логи сессии", callback_data=f"adm_test_logs:{idx}")])
    rows.append([
        InlineKeyboardButton(text="✏️ Токен", callback_data=f"adm_test_edit_tok:{idx}"),
        InlineKeyboardButton(text="✏️ Плечо", callback_data=f"adm_test_edit_lev:{idx}"),
    ])
    rows.append([
        InlineKeyboardButton(text="🔄 Обновить", callback_data=f"adm_test_acc:{idx}"),
        InlineKeyboardButton(text="🗑 Удалить", callback_data=f"adm_test_del:{idx}"),
    ])
    rows.append([InlineKeyboardButton(text="⬅️ К списку", callback_data="adm_test")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def kb_admin_test_del_confirm(lang: str, idx: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🗑 Да, удалить", callback_data=f"adm_test_del_go:{idx}")],
        [InlineKeyboardButton(text="⬅️ Отмена", callback_data=f"adm_test_acc:{idx}")],
    ])


# Окна статистики тест-торговли (ключ → подпись, секунды)
TEST_WINDOWS = (("1h", "1ч", 3600), ("3h", "3ч", 3 * 3600),
                ("8h", "8ч", 8 * 3600), ("24h", "24ч", 24 * 3600),
                ("all", "Всё", 0))


def kb_admin_test_tokens(lang: str, cur_win: str) -> InlineKeyboardMarkup:
    """Экран доходности токенов с переключателем окна."""
    win_row = [
        InlineKeyboardButton(
            text=("✅ " if key == cur_win else "") + label,
            callback_data=f"adm_test_tok:{key}",
        ) for key, label, _ in TEST_WINDOWS
    ]
    return InlineKeyboardMarkup(inline_keyboard=[
        win_row,
        [InlineKeyboardButton(text="🔄 Обновить", callback_data=f"adm_test_tok:{cur_win}"),
         InlineKeyboardButton(text=t(lang, "btn_back"), callback_data="adm_test")],
    ])


def kb_back_admin_test(lang: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text=t(lang, "btn_back"), callback_data="adm_test"),
    ]])

def kb_admin(lang: str, open_registration: bool = False) -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(text=t(lang, "btn_admin_users"), callback_data="adm_users"),
         InlineKeyboardButton(text=t(lang, "btn_admin_balance"), callback_data="adm_balance")],
        [InlineKeyboardButton(text=t(lang, "btn_admin_frozen"), callback_data="adm_frozen"),
         InlineKeyboardButton(text=t(lang, "btn_admin_codes"), callback_data="adm_codes")],
        [InlineKeyboardButton(text=t(lang, "btn_admin_tokens"), callback_data="adm_tokens"),
         InlineKeyboardButton(text=t(lang, "btn_admin_token_stats"), callback_data="adm_tok_stats")],
        [InlineKeyboardButton(text=t(lang, "btn_admin_servers"), callback_data="adm_servers"),
         InlineKeyboardButton(text=t(lang, "btn_admin_script"), callback_data="adm_scripts")],
        [InlineKeyboardButton(text=t(lang, "btn_admin_wallet"), callback_data="adm_wallet"),
         InlineKeyboardButton(text=t(lang, "btn_admin_config"), callback_data="adm_cfg")],
        [InlineKeyboardButton(text=t(lang, "btn_admin_multiplier"), callback_data="adm_mult")],
        [InlineKeyboardButton(text=t(lang, "btn_admin_sessions"), callback_data="adm_sessions"),
         InlineKeyboardButton(text="🪙 Очередь Биткоина", callback_data="adm_btc_queue")],
        [InlineKeyboardButton(text="🗄 Архив сессий", callback_data="adm_archive"),
         InlineKeyboardButton(text="📊 Отчёт", callback_data="adm_report")],
        [InlineKeyboardButton(text="🧪 Тестовая торговля", callback_data="adm_test")],
        [InlineKeyboardButton(text=t(lang, "btn_admin_refs"), callback_data="adm_refs")],
        [InlineKeyboardButton(text=t(lang, "btn_admin_broadcast"), callback_data="adm_broadcast")],
        [InlineKeyboardButton(text=t(lang, "btn_admin_trade_start"), callback_data="adm_trade_start")],
        [InlineKeyboardButton(
            text=("🔓 Свободная регистрация: ВКЛ" if open_registration
                  else "🔒 Свободная регистрация: ВЫКЛ"),
            callback_data="adm_open_reg_toggle",
        )],
        [InlineKeyboardButton(text=t(lang, "btn_back"), callback_data="back_main")],
    ]
    return InlineKeyboardMarkup(inline_keyboard=rows)

def kb_admin_config(lang: str, stop_price: float, max_balance_delta: float = 500.0,
                    max_trades: int = 500, freeze_per_trade: float = 0.4,
                    ref_min_withdraw: float = 50.0,
                    main_min_withdraw: float = 10.0,
                    rate_limit_cooldown: int = 60,
                    rate_limit_grace: int = 300,
                    broadcast_min_profit: float = 50.0,
                    broadcast_stopped_min_profit: float = 100.0,
                    daily_digest_min_profit: float = 2000.0,
                    withdraw_from_account_enabled: bool = False,
                    pos_freq_delay_min: int = 60,
                    pos_freq_delay_max: int = 100,
                    session_max_run_min: int = 0,
                    server_reboot_interval_min: int = 180,
                    trades_retention_min: int = 1440,
                    token_help_url: str = "",
                    stats_min_token: float = 10.0,
                    test_hourly_alert: float = 0.0,
                    hot_token_enabled: bool = False,
                    hot_token_min_sessions: int = 0,
                    hot_token_min_avg: float = 0.0,
                    hot_token_cooldown_min: int = 360) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(
            text=f"💸 Цена платного стопа: ${stop_price:.2f}",
            callback_data="adm_cfg_stop_price",
        )],
        [InlineKeyboardButton(
            text="🎁 Начислить бесплатные стопы юзеру",
            callback_data="adm_cfg_grant_stops",
        )],
        [InlineKeyboardButton(
            text=f"📈 Макс. дельта (balance): ${max_balance_delta:.2f}",
            callback_data="adm_cfg_max_bal_delta",
        )],
        [InlineKeyboardButton(
            text=f"🔁 Макс. сделок (trades): {max_trades}",
            callback_data="adm_cfg_max_trades",
        )],
        [InlineKeyboardButton(
            text=("⏲ Макс. время прокрута: "
                  + (f"{session_max_run_min} мин" if session_max_run_min > 0 else "выкл")),
            callback_data="adm_cfg_max_run_min",
        )],
        [InlineKeyboardButton(
            text=("♻️ Ребут серверов: "
                  + (f"{server_reboot_interval_min} мин" if server_reboot_interval_min > 0 else "выкл")),
            callback_data="adm_cfg_reboot_interval",
        )],
        [InlineKeyboardButton(
            text=("🗂 Хранение сделок: "
                  + (f"{trades_retention_min} мин" if trades_retention_min > 0 else "не удалять")),
            callback_data="adm_cfg_trades_retention",
        )],
        [InlineKeyboardButton(
            text=("❓ Ссылка «Что выбрать»: "
                  + ("задана" if token_help_url else "нет")),
            callback_data="adm_cfg_token_help",
        )],
        [InlineKeyboardButton(
            text=f"🔒 Залог за сделку: ${freeze_per_trade:.2f}",
            callback_data="adm_cfg_freeze_per_trade",
        )],
        [InlineKeyboardButton(
            text="🎁 Разделение профита (наш / юзер / реф)",
            callback_data="adm_cfg_split",
        )],
        [InlineKeyboardButton(
            text=f"💵 Мин. вывод рефа: ${ref_min_withdraw:.2f}",
            callback_data="adm_cfg_ref_min_withdraw",
        )],
        [InlineKeyboardButton(
            text=f"💵 Мин. вывод осн. баланса: ${main_min_withdraw:.2f}",
            callback_data="adm_cfg_main_min_withdraw",
        )],
        [InlineKeyboardButton(
            text=f"⏱ Rate-limit cooldown: {rate_limit_cooldown} сек",
            callback_data="adm_cfg_rl_cooldown",
        )],
        [InlineKeyboardButton(
            text=f"⏳ Rate-limit grace: {rate_limit_grace} сек",
            callback_data="adm_cfg_rl_grace",
        )],
        [InlineKeyboardButton(
            text=f"🐢 POS-FREQ вилка: {pos_freq_delay_min}–{pos_freq_delay_max} сек",
            callback_data="adm_cfg_pos_freq_delay",
        )],
        [InlineKeyboardButton(
            text="🪙 Биткоин — настройки",
            callback_data="adm_cfg_btc",
        )],
        [InlineKeyboardButton(
            text=f"📢 Мин. сумма для уведа всех: ${broadcast_min_profit:.2f}",
            callback_data="adm_cfg_bc_min_profit",
        )],
        [InlineKeyboardButton(
            text=f"📢 Мин. сумма уведа при завершении: ${broadcast_stopped_min_profit:.2f}",
            callback_data="adm_cfg_bc_stopped_min_profit",
        )],
        [InlineKeyboardButton(
            text=f"📅 Мин. PNL/сутки для дайджеста: ${daily_digest_min_profit:.2f}",
            callback_data="adm_cfg_daily_digest_min",
        )],
        [InlineKeyboardButton(
            text=f"🏆 Топ токены — показ от: ${stats_min_token:.0f}/день",
            callback_data="adm_cfg_stats_min_token",
        )],
        [InlineKeyboardButton(
            text=("🔥 Уведомить всех о горячем токене: ВКЛ"
                  if hot_token_enabled else "🔥 Уведомить всех о горячем токене: выкл"),
            callback_data="adm_cfg_hot_token_toggle",
        )],
        [InlineKeyboardButton(
            text=f"🔥 Мин. сессий на токене: {hot_token_min_sessions}",
            callback_data="adm_cfg_hot_token_min_sessions",
        )],
        [InlineKeyboardButton(
            text=f"🔥 Мин. средняя $/ч: ${hot_token_min_avg:.2f}",
            callback_data="adm_cfg_hot_token_min_avg",
        )],
        [InlineKeyboardButton(
            text=f"🔥 Антиспам: {hot_token_cooldown_min} мин",
            callback_data="adm_cfg_hot_token_cooldown",
        )],
        [InlineKeyboardButton(
            text=(f"🔔 Алерт теста: >${test_hourly_alert:.0f}/ч"
                  if test_hourly_alert > 0 else "🔔 Алерт теста: выкл"),
            callback_data="adm_cfg_test_alert",
        )],
        [InlineKeyboardButton(
            text=t(lang, "admin_warmup_url_btn"),
            callback_data="adm_cfg_warmup_url",
        )],
        [InlineKeyboardButton(
            text=("💸 Вывод с аккаунта: ВКЛ для всех"
                  if withdraw_from_account_enabled
                  else "💸 Вывод с аккаунта: только админам"),
            callback_data="adm_cfg_wfa_toggle",
        )],
        [InlineKeyboardButton(text=t(lang, "btn_back"), callback_data="admin")],
    ])

def kb_admin_config_btc(lang: str, btc_min_leverage: int,
                        window_trades: int, window_min_pct: float,
                        rest_min: int, rest_max: int,
                        sleep_initial: int, sleep_step_up: int,
                        sleep_step_down: int, sleep_streak: int,
                        sleep_min: int,
                        mode: str = "imbalance",
                        trade_interval_sec: int = 300,
                        imbalance_ratio: float = 4.0,
                        sustained_ratio: float = 2.0,
                        sustained_sec: int = 15,
                        min_strong_side_usd: float = 500000.0,
                        trade_interval_jitter_sec: int = 50,
                        sustained_jitter_sec: int = 5,
                        test_order_delay_sec: int = 3) -> InlineKeyboardMarkup:
    is_interval = (mode == "interval")
    mode_label = "⏱ Интервал (раз в N сек)" if is_interval else "📊 Обычный (отдых 1–60с)"
    strong_str = f"{min_strong_side_usd:,.0f}".replace(",", " ")
    rows: list[list[InlineKeyboardButton]] = [
        [InlineKeyboardButton(
            text=f"Режим: {mode_label}",
            callback_data="adm_cfg_btc_mode",
        )],
    ]
    if is_interval:
        rows += [
            [InlineKeyboardButton(
                text=f"Интервал между сделками: {trade_interval_sec} сек",
                callback_data="adm_cfg_btc_pt_interval",
            )],
            [InlineKeyboardButton(
                text=f"Разброс интервала: ±{trade_interval_jitter_sec} сек",
                callback_data="adm_cfg_btc_interval_jitter",
            )],
            [InlineKeyboardButton(
                text=f"Коэф дисбаланса: ×{imbalance_ratio:g}",
                callback_data="adm_cfg_btc_imb_ratio",
            )],
            [InlineKeyboardButton(
                text=f"Удержание (мин. перевес): ×{sustained_ratio:g}",
                callback_data="adm_cfg_btc_sus_ratio",
            )],
            [InlineKeyboardButton(
                text=f"Удержание: ≥{sustained_sec} сек",
                callback_data="adm_cfg_btc_sus_sec",
            )],
            [InlineKeyboardButton(
                text=f"Разброс удержания: ±{sustained_jitter_sec} сек",
                callback_data="adm_cfg_btc_sus_jitter",
            )],
            [InlineKeyboardButton(
                text=f"Мин. объём стороны: ${strong_str}",
                callback_data="adm_cfg_btc_min_strong",
            )],
        ]
    rows += [
        [InlineKeyboardButton(
            text=f"Мин. плечо: {btc_min_leverage}",
            callback_data="adm_cfg_btc_min_lev",
        )],
    ]
    # Окно/сон/отдых работают только в обычном режиме — в интервале их прячем,
    # там вход исключительно по ×4 + ×2/15с, а пауза = «Интервал между сделками».
    if not is_interval:
        rows += [
            [InlineKeyboardButton(
                text=f"Окно сделок: {window_trades}",
                callback_data="adm_cfg_btc_window_n",
            )],
            [InlineKeyboardButton(
                text=f"Мин. % профита за окно: {window_min_pct:g}%",
                callback_data="adm_cfg_btc_window_pct",
            )],
            [InlineKeyboardButton(
                text=f"Отдых между сделками: {rest_min}-{rest_max} сек",
                callback_data="adm_cfg_btc_rest",
            )],
            [InlineKeyboardButton(
                text=f"Старт сна: {sleep_initial} сек",
                callback_data="adm_cfg_btc_sleep_init",
            )],
            [InlineKeyboardButton(
                text=f"Шаг сна вверх: +{sleep_step_up} сек",
                callback_data="adm_cfg_btc_sleep_up",
            )],
            [InlineKeyboardButton(
                text=f"Шаг сна вниз: -{sleep_step_down} сек / {sleep_streak} успехов",
                callback_data="adm_cfg_btc_sleep_down",
            )],
            [InlineKeyboardButton(
                text=f"Мин. сон: {sleep_min} сек",
                callback_data="adm_cfg_btc_sleep_min",
            )],
        ]
    rows += [
        [InlineKeyboardButton(
            text=f"Задержка после тест-ордера: {test_order_delay_sec} сек",
            callback_data="adm_cfg_btc_test_delay",
        )],
        [InlineKeyboardButton(text=t(lang, "btn_back"), callback_data="adm_cfg")],
    ]
    return InlineKeyboardMarkup(inline_keyboard=rows)

def kb_admin_users_page(lang: str, users: list[dict], page: int, total: int,
                        per_page: int) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for u in users:
        uname = u.get("username") or str(u["user_id"])
        rows.append([InlineKeyboardButton(
            text=f"📊 @{uname}",
            callback_data=f"adm_user_stats:{u['user_id']}",
        )])
    nav: list[InlineKeyboardButton] = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="◀️", callback_data=f"adm_users_pg:{page - 1}"))
    nav.append(InlineKeyboardButton(text=f"{page + 1}/{max(1, (total + per_page - 1) // per_page)}",
                                    callback_data="noop"))
    if (page + 1) * per_page < total:
        nav.append(InlineKeyboardButton(text="▶️", callback_data=f"adm_users_pg:{page + 1}"))
    if nav:
        rows.append(nav)
    rows.append([InlineKeyboardButton(text="🔍 Найти по id / @username",
                                       callback_data="adm_users_search")])
    rows.append([InlineKeyboardButton(text=t(lang, "btn_admin_blocked"), callback_data="adm_blocked")])
    rows.append([InlineKeyboardButton(text=t(lang, "btn_back"), callback_data="admin")])
    return InlineKeyboardMarkup(inline_keyboard=rows)

def kb_admin_user_stats(lang: str, user_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="💰 Индивидуальное разделение",
                              callback_data=f"adm_user_split:{user_id}")],
        [InlineKeyboardButton(text=t(lang, "btn_back"), callback_data="adm_users")],
    ])

def kb_admin_blocked(lang: str, blocked: list[dict], page: int, total: int,
                     per_page: int) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for a in blocked:
        rows.append([InlineKeyboardButton(
            text=f"🔓 {a.get('name', '')} (uid {a['user_id']})",
            callback_data=f"adm_blk_unblock:{a['user_id']}:{a['idx']}",
        )])
    nav: list[InlineKeyboardButton] = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="◀️", callback_data=f"adm_blocked_pg:{page - 1}"))
    nav.append(InlineKeyboardButton(text=f"{page + 1}/{max(1, (total + per_page - 1) // per_page)}",
                                    callback_data="noop"))
    if (page + 1) * per_page < total:
        nav.append(InlineKeyboardButton(text="▶️", callback_data=f"adm_blocked_pg:{page + 1}"))
    if nav:
        rows.append(nav)
    rows.append([InlineKeyboardButton(text=t(lang, "btn_back"), callback_data="adm_users")])
    return InlineKeyboardMarkup(inline_keyboard=rows)
