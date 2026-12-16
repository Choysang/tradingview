"""Multi-user site authentication & admin user-management routes (extracted from routes_bf_live)."""
from __future__ import annotations

from fastapi import APIRouter, Body, Request

from . import site_auth as SA
from .envelope import ApiError, meta, respond_backfill

router = APIRouter(prefix="/v1/x/bf/live", tags=["site-auth"])
LANE = "live"


@router.get(
    "/auth/me",
    operation_id="getCurrentSiteUser",
    summary="查询当前已登录网站账号信息与角色权限",
    openapi_extra={"x-auth": "public"},
)
def auth_me(request: Request):
    u = SA.current_site_user(request)
    is_admin = bool(u.get("is_admin"))
    perms = (
        ["全站行情与深度诊股", "三周期策略进化与自动调优", "触发大模型(gpt-6-luna)选股复核", "系统巡检自愈与数据同步", "用户与权限管理后台"]
        if is_admin
        else ["全站行情、选股与深度诊股只读浏览", "盘中按需刷新行情", "个人自选、笔记与画线", "修改本人登录密码"]
    )
    return respond_backfill(
        LANE,
        "SiteAuthMeResponse",
        {**u, "permissions_cn": perms},
        meta(quality_status="valid"),
    )


@router.post(
    "/auth/change-password",
    operation_id="changeOwnSitePassword",
    summary="当前登录用户修改本人密码（至少12位，修改后自动签发新会话并退出旧设备）",
    openapi_extra={"x-auth": "session"},
)
def auth_change_password(request: Request, body: dict | None = Body(default=None)):
    payload = body or {}
    u = SA.current_site_user(request)
    cur_pw = str(payload.get("current_password") or "")
    new_pw = str(payload.get("new_password") or "")
    try:
        updated_view, new_hash = SA.change_own_password(u["username"], current_password=cur_pw, new_password=new_pw)
    except PermissionError as exc:
        raise ApiError(403, "INVALID_PASSWORD", str(exc)) from exc
    except ValueError as exc:
        raise ApiError(400, "INVALID_PASSWORD", str(exc)) from exc
    except KeyError as exc:
        raise ApiError(404, "USER_NOT_FOUND", str(exc)) from exc

    resp = respond_backfill(
        LANE,
        "SiteChangePasswordResponse",
        {"ok": True, "user": updated_view, "message": "密码修改成功，旧设备会话已全部自动失效。"},
        meta(quality_status="valid"),
    )
    creds = SA.credentials()
    if creds is not None:
        _, key = creds
        tok = SA.issue_for_user(
            key,
            {"username": updated_view["username"], "role": updated_view["role"], "password_hash": new_hash},
        )
        resp.set_cookie(
            SA.COOKIE,
            tok,
            max_age=SA.SESSION_SECONDS,
            httponly=True,
            secure=SA._https(request),
            samesite="lax",
            path="/",
        )
    return resp


@router.get(
    "/admin/users",
    operation_id="adminListSiteUsers",
    summary="管理员查询全站账号列表（不含任何密码明文或哈希）",
    openapi_extra={"x-auth": "operator"},
)
def admin_list_users(request: Request):
    SA.require_admin(request)
    return respond_backfill(
        LANE,
        "SiteAdminUserListResponse",
        {"users": SA.list_users_public(), "min_password_len": SA.MIN_PASSWORD_LEN},
        meta(quality_status="valid"),
    )


@router.post(
    "/admin/users",
    operation_id="adminCreateSiteUser",
    summary="管理员新建账号（支持自动生成高强度随机密码并仅一次性返回）",
    openapi_extra={"x-auth": "operator"},
)
def admin_create_user(request: Request, body: dict | None = Body(default=None)):
    SA.require_admin(request)
    payload = body or {}
    try:
        view, generated = SA.create_site_user(
            username=str(payload.get("username") or ""),
            display_name=str(payload.get("display_name") or "").strip() or None,
            role=str(payload.get("role") or "member").strip().lower(),
            password=str(payload.get("password") or "") or None,
            generate_password=bool(payload.get("generate_password", False)),
        )
    except ValueError as exc:
        raise ApiError(400, "INVALID_USER_PARAMS", str(exc)) from exc
    return respond_backfill(
        LANE,
        "SiteAdminUserPasswordResponse",
        {
            "ok": True,
            "user": view,
            "generated_password": generated,
            "message": f"账号「{view['username']}」创建成功。" + ("请妥善保存一次性生成的初始密码。" if generated else ""),
        },
        meta(quality_status="valid"),
    )


@router.post(
    "/admin/users/{username}/reset-password",
    operation_id="adminResetSiteUserPassword",
    summary="管理员重置指定账号密码（可自定义或自动生成随机强密码，旧会话立即失效）",
    openapi_extra={"x-auth": "operator"},
)
def admin_reset_user_password(username: str, request: Request, body: dict | None = Body(default=None)):
    SA.require_admin(request)
    payload = body or {}
    new_pw = str(payload.get("new_password") or "") or None
    gen_pw = bool(payload["generate_password"]) if "generate_password" in payload else (new_pw is None)
    try:
        view, generated = SA.reset_site_user_password(
            username,
            new_password=new_pw,
            generate_password=gen_pw,
        )
    except KeyError as exc:
        raise ApiError(404, "USER_NOT_FOUND", str(exc)) from exc
    except ValueError as exc:
        raise ApiError(400, "INVALID_PASSWORD", str(exc)) from exc
    return respond_backfill(
        LANE,
        "SiteAdminUserPasswordResponse",
        {
            "ok": True,
            "user": view,
            "generated_password": generated,
            "message": f"已重置「{view['username']}」密码，该账号所有旧登录会话已强制下线。",
        },
        meta(quality_status="valid"),
    )


@router.post(
    "/admin/users/{username}/status",
    operation_id="adminSetSiteUserStatus",
    summary="管理员启用或停用指定子账号（停用后该账号立即无法访问）",
    openapi_extra={"x-auth": "operator"},
)
def admin_set_user_status(username: str, request: Request, body: dict | None = Body(default=None)):
    actor = SA.require_admin(request)
    payload = body or {}
    if "enabled" not in payload:
        raise ApiError(400, "INVALID_CONTRACT", "缺少 enabled 参数")
    try:
        view = SA.set_site_user_status(username, enabled=bool(payload["enabled"]), actor_username=actor["username"])
    except KeyError as exc:
        raise ApiError(404, "USER_NOT_FOUND", str(exc)) from exc
    except ValueError as exc:
        raise ApiError(400, "INVALID_OPERATION", str(exc)) from exc
    return respond_backfill(
        LANE,
        "SiteAdminUserStatusResponse",
        {"ok": True, "user": view, "message": f"账号「{view['username']}」已{'启用' if view['enabled'] else '停用'}。"},
        meta(quality_status="valid"),
    )


@router.delete(
    "/admin/users/{username}",
    operation_id="adminDeleteSiteUser",
    summary="管理员永久删除指定子账号",
    openapi_extra={"x-auth": "operator"},
)
def admin_delete_user(username: str, request: Request):
    actor = SA.require_admin(request)
    try:
        removed = SA.delete_site_user(username, actor_username=actor["username"])
    except KeyError as exc:
        raise ApiError(404, "USER_NOT_FOUND", str(exc)) from exc
    except ValueError as exc:
        raise ApiError(400, "INVALID_OPERATION", str(exc)) from exc
    return respond_backfill(
        LANE,
        "SiteAdminDeleteUserResponse",
        {"ok": True, "deleted": removed, "message": f"账号「{removed['username']}」已永久删除。"},
        meta(quality_status="valid"),
    )
