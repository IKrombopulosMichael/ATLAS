
import asyncio

from app.discovery.provider_service import (
    create_default_provider_discovery_service,
)

from app.discovery.provider_storage import (
    list_discovered_providers,
)


async def main():
    service = create_default_provider_discovery_service()

    report = await service.discover()

    print("\n=== PROVIDER DISCOVERY REPORT ===")
    print(f"Discovered: {report['discovered']}")
    print(f"Saved: {report['saved']}")
    print(f"Sources scanned: {report['sources_scanned']}")
    print(f"Errors: {report['errors']}")

    providers = list_discovered_providers(
        "litellm_provider_directory"
    )

    print("\n=== DISCOVERED PROVIDERS ===")

    for provider in providers:
        print(
            f"{provider['provider_id']} - "
            f"{provider['display_name']}"
        )


if __name__ == "__main__":
    asyncio.run(main())
