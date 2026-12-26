import argparse
import asyncio
import json
import sys
from datetime import datetime
from getpass import getpass
from uuid import UUID

from app.core.config import Settings
from app.core.errors import GatewayError
from app.db.session import Database
from app.registry.models import ModelRegistry
from app.schemas.admin import KeyCreate, TenantCreate
from app.services.admin import AdminService
from app.services.admin_auth import AdminAuth
from app.services.baseline import BaselinePricing
from app.services.credential_encryption import CredentialEncryption
from app.services.demo_data import seed_demo_data
from app.services.redis_runtime import RedisRuntime
from app.services.rollups import RollupJob


async def execute(args: argparse.Namespace) -> None:
    settings = Settings()
    if settings.app_env == "production" and args.command in ("seed", "demo-data"):
        raise GatewayError(
            400, "Demo fixtures require a non-production environment.", "demo_disabled"
        )
    database = Database(settings)
    try:
        registry = ModelRegistry.load(settings.models_path)
        admin = AdminService(database.sessions, settings, registry)
        if args.command == "rotate-provider-credentials":
            count = await CredentialEncryption.from_settings(settings).rotate_connections(
                database.sessions
            )
            print(f"Re-encrypted {count} provider connections.")
        elif args.command == "rollup":
            count = await RollupJob(database.sessions, registry).backfill(
                args.since, wait_for_lock=True
            )
            print(f"Completed {count} rollup batches.")
        elif args.command == "demo-data":
            tenant_id, count = await seed_demo_data(
                database.sessions, BaselinePricing(registry), args.slug
            )
            await RollupJob(database.sessions, registry).backfill(wait_for_lock=True)
            print(
                json.dumps(
                    {"tenant_id": str(tenant_id), "slug": args.slug, "seeded_requests": count}
                )
            )
        elif args.command == "create-admin":
            password = await asyncio.to_thread(getpass, "Password (minimum 12 characters): ")
            confirmation = await asyncio.to_thread(getpass, "Confirm password: ")
            if password != confirmation:
                raise GatewayError(400, "Passwords do not match.", "password_mismatch")
            redis = RedisRuntime(settings)
            try:
                user = await AdminAuth(database.sessions, settings, redis).create(
                    args.username, password
                )
                print(f"Created admin: {user.username}")
            finally:
                await redis.close()
        elif args.command == "create-tenant":
            tenant = await admin.create_tenant(TenantCreate(name=args.name, slug=args.slug))
            print(tenant.model_dump_json())
        else:
            key = (
                await admin.seed(semantic_cache=getattr(args, "semantic_cache", False))
                if args.command == "seed"
                else await admin.create_key(UUID(args.tenant_id), KeyCreate(name=args.name))
            )
            print(
                "WARNING: This key is shown once. Store it securely; it cannot be recovered.",
                file=sys.stderr,
            )
            print(key.model_dump_json())
    finally:
        await database.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="LLM Gateway administration")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser(
        "rotate-provider-credentials", help="Re-encrypt provider keys with the current key version"
    )
    rollup = commands.add_parser("rollup")
    rollup.add_argument("--since", type=datetime.fromisoformat)
    demo = commands.add_parser("demo-data", help="Seed a tenant with synthetic dashboard usage")
    demo.add_argument("--slug", default="demo-dashboard")
    administrator = commands.add_parser("create-admin")
    administrator.add_argument("--username", required=True)
    tenant = commands.add_parser("create-tenant")
    tenant.add_argument("--name", required=True)
    tenant.add_argument("--slug", required=True)
    key = commands.add_parser("create-key")
    key.add_argument("--tenant-id", required=True)
    key.add_argument("--name", default="default")
    seed = commands.add_parser("seed")
    seed.add_argument(
        "--semantic-cache", action="store_true", help="Opt the demo tenant into semantic caching"
    )
    try:
        asyncio.run(execute(parser.parse_args()))
    except GatewayError as exc:
        parser.exit(1, f"{exc.code}: {exc.message}\n")
    except Exception:
        parser.exit(
            1, "Operation failed. Check database connectivity, migrations, and arguments.\n"
        )


if __name__ == "__main__":
    main()
