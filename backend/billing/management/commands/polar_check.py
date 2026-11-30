"""Verify the Polar billing configuration against the real API.

`python manage.py polar_check` answers the only question that matters when
checkout misbehaves: does the token work *and* do the configured product ids
exist in that same environment? Polar returns 404 for a product that belongs to
the other environment (sandbox vs live) or to another organization, which is
invisible from the app otherwise.

Production always talks to the live API (the base defaults to it); a sandbox
base is refused there, so this command also flags that wiring in red.

Run it after changing POLAR_* on Render (Render shell) and after each deploy.
"""

from django.core.management.base import BaseCommand

from billing.services import verify_polar_configuration


class Command(BaseCommand):
    help = "Probe the configured Polar environment: token, API host, product ids."

    def handle(self, *args, **options):
        report = verify_polar_configuration()
        environment = report["environment"]
        self.stdout.write(
            f"Polar API : {report['api_base']} ({environment}, from {report['api_base_source']})"
        )
        if report["production"] and environment == "sandbox":
            self.stdout.write(
                self.style.ERROR(
                    "ERROR     : this deployment is production (DEBUG=False) but the base is "
                    "the Polar SANDBOX API — checkout and portal are refused. Unset "
                    "POLAR_API_BASE_URL (the default is the live API) and redeploy."
                )
            )

        token_ok = report["token_message"].startswith("token accepted")
        token_style = self.style.SUCCESS if token_ok else self.style.ERROR
        self.stdout.write(token_style(f"Token     : {report['token_message']}"))

        failures = 0
        for plan, entry in report["products"].items():
            label = f"Plan {plan:<9}: "
            if entry["ok"]:
                self.stdout.write(
                    self.style.SUCCESS(f"{label}{entry['product_id']} -> {entry['message']}")
                )
            else:
                failures += 1
                shown = entry["product_id"] or "<unset>"
                self.stdout.write(self.style.WARNING(f"{label}{shown} -> {entry['message']}"))

        if failures:
            self.stdout.write(
                self.style.WARNING(
                    "Checkout will not work for the plans above. Copy the product ids from the "
                    f"Polar {environment} dashboard and use a token from that same organization."
                )
            )
