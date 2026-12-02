"""HTTP routes and request dependencies for this owner. App lifecycle stays in main."""

from fastapi import Cookie, Depends, Header, HTTPException, Query, Request, Response

from fastapi.security import OAuth2PasswordRequestForm

from fastapi.responses import JSONResponse

from sqlalchemy import select, delete, func, or_, text, update

from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from sqlalchemy.orm import Session

from cinema_platform.auth import Principal, extract_client_ip, require_service_caller

from ..models import User, Role, Permission, RolePermission, LoginSession, utcnow

from ..rate_limit import LoginRateLimiter

from ..schemas import (
    RegisterRequest,
    IntrospectionRequest,
    RoleAssignment,
    PermissionAssignment,
    ProfileRequest,
    ProfileUpdate,
    PasswordChangeRequest,
    EmployeeCreate,
    EmployeeWrite,
    AccountStatus,
)

from .. import tokens

from fastapi import APIRouter

REFRESH_COOKIE = "refresh_token"


def set_refresh_cookie(response, settings, token, max_age):
    response.set_cookie(
        key=REFRESH_COOKIE,
        value=token,
        max_age=max_age,
        httponly=True,
        secure=settings.refresh_cookie_secure,
        samesite="lax",
        path=settings.refresh_cookie_path,
    )


def clear_refresh_cookie(response, settings):
    response.delete_cookie(
        key=REFRESH_COOKIE,
        httponly=True,
        secure=settings.refresh_cookie_secure,
        samesite="lax",
        path=settings.refresh_cookie_path,
    )

MANAGEMENT = {
    "reviews.moderate",
    "films.manage",
    "rooms.manage",
    "showtimes.manage",
    "seat_types.manage",
    "users.manage",
    "roles.manage",
    "knowledge.manage",
    "reports.view",
    "payments.reconcile",
}
PRIVILEGED_ACCOUNT_PERMISSIONS = frozenset({"users.manage", "roles.manage"})


def profile(user):
    return dict(
        id=user.id,
        username=user.username,
        email=user.email,
        full_name=user.full_name,
        phone=user.phone,
        role=user.role,
    )


def employee(user):
    return {**profile(user), "role_id": user.role_id, "is_active": user.is_active}


def permissions(db, user):
    return list(
        db.scalars(
            select(Permission.code)
            .join(RolePermission)
            .where(RolePermission.role_id == user.role_id)
            .order_by(Permission.code)
        )
    )


def create_router(app, engine, settings, logger, cache=None):
    router = APIRouter()
    limiter = LoginRateLimiter(
        cache,
        window_seconds=settings.login_rate_window_seconds,
        max_per_user=settings.login_max_attempts_per_user,
        max_per_ip=settings.login_max_attempts_per_ip,
        logger=logger,
    )
    password_limiter = LoginRateLimiter(
        cache,
        window_seconds=settings.login_rate_window_seconds,
        max_per_user=settings.login_max_attempts_per_user,
        max_per_ip=settings.login_max_attempts_per_ip,
        namespace="password-change",
        too_many_message="Quá nhiều lần đổi mật khẩu thất bại. Vui lòng thử lại sau.",
        logger=logger,
    )

    def database():
        with Session(engine) as db:
            yield db

    def writes():
        if not settings.writes_enabled:
            raise HTTPException(503, "Identity đang chuyển dữ liệu")

    def allow(*callers: str):
        return Depends(require_service_caller(lambda: settings.caller_key_hashes, callers))

    def bearer(authorization: str = Header(default="")):
        scheme, _, token = authorization.partition(" ")
        if scheme.lower() != "bearer" or not token or len(token) > 8192:
            raise HTTPException(401, "Bearer token required")
        return token

    def current(token=Depends(bearer), db=Depends(database)):
        user, _ = tokens.validate(db, settings, token)
        return user

    def require(code):
        def check(user=Depends(current), db=Depends(database)):
            if code not in permissions(db, user):
                raise HTTPException(403, "Bạn không có quyền thực hiện chức năng này")
            return user

        return check

    def management(user=Depends(current), db=Depends(database)):
        if not MANAGEMENT.intersection(permissions(db, user)):
            raise HTTPException(403, "Bạn không có quyền truy cập trang quản trị")
        return user

    def get_user(db, user_id):
        user = db.scalar(
            select(User)
            .where(User.id == user_id)
            .with_for_update(of=User)
            .execution_options(populate_existing=True)
        )
        if user is None:
            raise HTTPException(404, "Không tìm thấy tài khoản")
        return user

    def commit(db):
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            raise HTTPException(409, "Tài khoản hoặc email đã tồn tại") from None

    @router.get("/health/live")
    def live():
        return {"status": "ok", "service": "identity"}

    @router.get("/health/ready")
    def ready():
        try:
            with engine.connect() as conn:
                conn.execute(text("SELECT 1 FROM login_sessions LIMIT 0"))
            if cache is not None or settings.writes_enabled:
                if cache is None:
                    raise RuntimeError("Identity rate-limit store is not configured")
                cache.ping()
        except Exception:
            return JSONResponse(
                {"status": "not_ready", "service": "identity"}, status_code=503
            )
        return {"status": "ready", "service": "identity"}

    @router.get(
        "/internal/v1/migration/state",
        dependencies=[allow("identity", "operator")],
        include_in_schema=False,
    )
    def migration_state():
        return {"writes_enabled": settings.writes_enabled}

    @router.post(
        "/internal/v1/auth/introspect",
        response_model=Principal,
        dependencies=[
            allow(
                "ai",
                "booking",
                "catalog",
                "cinema",
                "notification",
                "payment",
                "review",
                "reporting",
                "operator",
            )
        ],
        include_in_schema=False,
    )
    def introspect(body: IntrospectionRequest, db=Depends(database)):
        user, _ = tokens.validate(db, settings, body.token)
        return Principal(
            user_id=user.id,
            role=user.role,
            is_active=user.is_active,
            permissions=permissions(db, user),
        )

    @router.post(
        "/internal/v1/auth/context",
        dependencies=[allow("operator")],
        include_in_schema=False,
    )
    def auth_context(body: IntrospectionRequest, db=Depends(database)):
        user, _ = tokens.validate(db, settings, body.token)
        return {**employee(user), "permissions": permissions(db, user)}

    @router.post(
        "/internal/v1/users/profiles",
        dependencies=[allow("booking", "review")],
        include_in_schema=False,
    )
    def profiles(body: ProfileRequest, db=Depends(database)):
        # Explicit allowlist: never expose password hashes, tokens or session data.
        return [
            {**profile(user), "avatar": user.avatar}
            for user in db.scalars(select(User).where(User.id.in_(set(body.user_ids))))
        ]

    @router.post("/auth/register", dependencies=[Depends(writes)])
    def register(body: RegisterRequest, db=Depends(database)):
        role = db.scalar(select(Role).where(Role.code == "USER"))
        if not role:
            raise HTTPException(503, "Default role is not configured")
        if db.scalar(
            select(User.id).where(
                or_(User.username == body.username, User.email == str(body.email))
            )
        ):
            raise HTTPException(400, "Username or email already exists")
        user = User(
            **body.model_dump(exclude={"role_id", "password"}),
            role_id=role.id,
            password=tokens.passwords.hash(body.password)
        )
        db.add(user)
        commit(db)
        return profile(user)

    @router.post("/auth/login", dependencies=[Depends(writes)])
    def login(
        request: Request,
        response: Response,
        form: OAuth2PasswordRequestForm = Depends(),
        db=Depends(database),
    ):
        client_ip = extract_client_ip(request, require_valid_ip=False, fallback="unknown")
        reservation = limiter.reserve(client_ip, form.username)
        outcome = "aborted"
        try:
            user = db.scalar(select(User).where(User.username == form.username))
            user_id = user.id if (user and user.is_active) else None
            candidate_hash = user.password if user_id is not None else None
            # Release the read transaction before bcrypt.
            db.rollback()
            if not tokens.verify_password(form.password, candidate_hash):
                outcome = "failure"
                raise HTTPException(401, "Invalid username or password")
            locked = db.scalar(
                select(User)
                .where(User.id == user_id)
                .with_for_update(of=User)
                .execution_options(populate_existing=True)
            )
            if not locked or not locked.is_active or locked.password != candidate_hash:
                outcome = "failure"
                raise HTTPException(401, "Invalid username or password")
            access, refresh, max_age = tokens.login(db, settings, locked)
            commit(db)
            outcome = "success"
        finally:
            limiter.finish(client_ip, form.username, reservation, outcome=outcome)
        set_refresh_cookie(response, settings, refresh, max_age)
        return {"access_token": access, "token_type": "bearer"}

    @router.get("/auth/me")
    def me(user=Depends(current)):
        return profile(user)

    @router.post("/auth/refresh", dependencies=[Depends(writes)])
    def refresh(
        response: Response,
        refresh_token: str | None = Cookie(default=None, alias=REFRESH_COOKIE),
        db=Depends(database),
    ):
        if not refresh_token or len(refresh_token) > 8192:
            err = JSONResponse({"detail": "Refresh token required"}, status_code=401)
            if refresh_token is not None:
                clear_refresh_cookie(err, settings)
            return err
        try:
            access, new_refresh, max_age = tokens.rotate(db, settings, refresh_token)
            commit(db)
        except HTTPException as exc:
            err = JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
            clear_refresh_cookie(err, settings)
            return err
        set_refresh_cookie(response, settings, new_refresh, max_age)
        return {"access_token": access, "token_type": "bearer"}

    @router.post("/auth/logout", dependencies=[Depends(writes)])
    def logout(response: Response, token=Depends(bearer), db=Depends(database)):
        _, session = tokens.validate(db, settings, token, lock=True)
        session.revoked_at = utcnow()
        commit(db)
        clear_refresh_cookie(response, settings)
        return {"success": True, "message": "Logged out successfully"}

    @router.put("/user/profile", dependencies=[Depends(writes)])
    def update_profile(
        body: ProfileUpdate,
        user=Depends(current),
        db=Depends(database),
    ):
        row = get_user(db, user.id)
        row.full_name = body.full_name
        row.email = str(body.email)
        row.phone = body.phone
        commit(db)
        return profile(row)

    @router.put("/user/password", dependencies=[Depends(writes)])
    def change_password(
        body: PasswordChangeRequest,
        request: Request,
        response: Response,
        token=Depends(bearer),
        db=Depends(database),
    ):
        user, session = tokens.validate(db, settings, token)
        user_id, session_id, candidate_hash = user.id, session.id, user.password
        # Release the read transaction before touching Redis or bcrypt.
        db.rollback()
        client_ip = extract_client_ip(request, require_valid_ip=False, fallback="unknown")
        rate_key = str(user_id)
        reservation = password_limiter.reserve(client_ip, rate_key)
        outcome = "aborted"
        try:
            if not tokens.verify_password(body.current_password, candidate_hash):
                outcome = "failure"
                raise HTTPException(400, "Mật khẩu hiện tại không chính xác")
            if body.new_password == body.current_password:
                raise HTTPException(400, "Mật khẩu mới phải khác mật khẩu hiện tại")
            new_hash = tokens.passwords.hash(body.new_password)
            locked = db.scalar(
                select(User)
                .where(User.id == user_id)
                .with_for_update(of=User)
                .execution_options(populate_existing=True)
            )
            locked_session = db.scalar(
                select(LoginSession)
                .where(LoginSession.id == session_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            if not locked or not locked.is_active:
                raise HTTPException(403, "Tài khoản đã bị khóa")
            if (
                not locked_session
                or locked_session.revoked_at
                or tokens.aware(locked_session.expires_at) <= utcnow()
            ):
                raise HTTPException(401, "Session expired or revoked")
            if locked.password != candidate_hash:
                raise HTTPException(409, "Mật khẩu đã thay đổi ở phiên khác; vui lòng thử lại")
            locked.password = new_hash
            db.execute(
                update(LoginSession)
                .where(LoginSession.user_id == locked.id, LoginSession.revoked_at.is_(None))
                .values(revoked_at=utcnow())
            )
            access, refresh, max_age = tokens.login(db, settings, locked)
            commit(db)
            outcome = "success"
        finally:
            password_limiter.finish(client_ip, rate_key, reservation, outcome=outcome)
        set_refresh_cookie(response, settings, refresh, max_age)
        return {"access_token": access, "token_type": "bearer", "message": "Đổi mật khẩu thành công"}

    @router.get("/admin/session")
    def admin_session(user=Depends(management), db=Depends(database)):
        return {
            "user": {
                k: v
                for k, v in profile(user).items()
                if k in {"id", "username", "full_name", "role"}
            },
            "permissions": permissions(db, user),
        }

    @router.get("/admin/employees")
    def employees(
        q: str = Query("", max_length=100),
        offset: int = Query(0, ge=0),
        limit: int = Query(50, ge=1, le=200),
        user=Depends(require("users.manage")),
        db=Depends(database),
    ):
        query = select(User)
        if q:
            query = query.where(
                or_(
                    User.username.icontains(q, autoescape=True),
                    User.full_name.icontains(q, autoescape=True),
                    User.email.icontains(q, autoescape=True),
                )
            )
        total = db.scalar(
            select(func.count()).select_from(query.order_by(None).subquery())
        )
        return {
            "items": [
                employee(u)
                for u in db.scalars(
                    query.order_by(User.id.desc()).offset(offset).limit(limit)
                ).unique()
            ],
            "total": total,
        }

    @router.post("/admin/employees", status_code=201, dependencies=[Depends(writes)])
    def create_employee(
        body: EmployeeCreate,
        user=Depends(require("users.manage")),
        role_admin=Depends(require("roles.manage")),
        db=Depends(database),
    ):
        role = db.get(Role, body.role_id)
        if not role:
            raise HTTPException(404, "Vai trò không tồn tại")
        if role.code == "USER":
            raise HTTPException(400, "Tài khoản nhân viên phải có vai trò nhân viên")
        row = User(
            **body.model_dump(exclude={"password"}),
            password=tokens.passwords.hash(body.password)
        )
        db.add(row)
        commit(db)
        return employee(row)

    def require_target_manage_authority(db, actor, target):
        if (
            PRIVILEGED_ACCOUNT_PERMISSIONS.intersection(permissions(db, target))
            and "roles.manage" not in permissions(db, actor)
        ):
            raise HTTPException(
                403, "Bạn cần quyền quản lý vai trò để thay đổi tài khoản quản trị"
            )

    @router.put("/admin/employees/{user_id}", dependencies=[Depends(writes)])
    def update_employee(
        user_id: int,
        body: EmployeeWrite,
        user=Depends(require("users.manage")),
        db=Depends(database),
    ):
        row = get_user(db, user_id)
        require_target_manage_authority(db, user, row)
        for key, value in body.model_dump().items():
            setattr(row, key, value)
        commit(db)
        return employee(row)

    @router.put("/admin/employees/{user_id}/status", dependencies=[Depends(writes)])
    def account_status(
        user_id: int,
        body: AccountStatus,
        user=Depends(require("users.manage")),
        db=Depends(database),
    ):
        row = get_user(db, user_id)
        if row.id == user.id and not body.is_active:
            raise HTTPException(409, "Không thể tự khóa tài khoản đang đăng nhập")
        require_target_manage_authority(db, user, row)
        row.is_active = body.is_active
        if not body.is_active:
            db.execute(
                update(LoginSession)
                .where(
                    LoginSession.user_id == row.id, LoginSession.revoked_at.is_(None)
                )
                .values(revoked_at=utcnow())
            )
        commit(db)
        return employee(row)

    @router.get("/access-control/roles")
    def roles(user=Depends(require("roles.manage")), db=Depends(database)):
        return [
            dict(id=r.id, code=r.code, name=r.name)
            for r in db.scalars(select(Role).order_by(Role.id))
        ]

    @router.get("/access-control/permissions")
    def all_permissions(user=Depends(require("roles.manage")), db=Depends(database)):
        return [
            dict(id=p.id, code=p.code, name=p.name)
            for p in db.scalars(select(Permission).order_by(Permission.id))
        ]

    @router.get("/access-control/roles/{role_id}/permissions")
    def role_permissions(
        role_id: int, user=Depends(require("roles.manage")), db=Depends(database)
    ):
        return [
            dict(id=p.id, code=p.code, name=p.name)
            for p in db.scalars(
                select(Permission)
                .join(RolePermission)
                .where(RolePermission.role_id == role_id)
            )
        ]

    @router.put("/access-control/users/{user_id}/role", dependencies=[Depends(writes)])
    def assign_role(
        user_id: int,
        body: RoleAssignment,
        user=Depends(require("roles.manage")),
        db=Depends(database),
    ):
        row, role = get_user(db, user_id), db.get(Role, body.role_id)
        if not role:
            raise HTTPException(404, "Vai trò không tồn tại")
        if row.id == user.id and row.role_id != role.id:
            raise HTTPException(409, "Không thể tự thay đổi vai trò đang sử dụng")
        row.role_id = role.id
        commit(db)
        return {"user_id": row.id, "role_id": role.id, "role": role.code}

    @router.put(
        "/access-control/roles/{role_id}/permissions", dependencies=[Depends(writes)]
    )
    def assign_permissions(
        role_id: int,
        body: PermissionAssignment,
        user=Depends(require("roles.manage")),
        db=Depends(database),
    ):
        if not db.get(Role, role_id):
            raise HTTPException(404, "Vai trò không tồn tại")
        if role_id == user.role_id:
            raise HTTPException(409, "Không thể sửa quyền của vai trò đang sử dụng")
        ids = set(body.permission_ids)
        if set(db.scalars(select(Permission.id).where(Permission.id.in_(ids)))) != ids:
            raise HTTPException(400, "Danh sách quyền không hợp lệ")
        db.execute(delete(RolePermission).where(RolePermission.role_id == role_id))
        db.add_all([RolePermission(role_id=role_id, permission_id=i) for i in ids])
        commit(db)
        return {"role_id": role_id, "permission_ids": sorted(ids)}

    return router
