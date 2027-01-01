"""Licence keys: which plan a key belongs to, and where the plans are. Polar is asked directly; there is no licence server."""
from __future__ import annotations

import importlib
import json
import urllib.error
import urllib.request

from . import __version__, plugins
from .core import _opener

POLAR_ORG = "6ad1602a-1bff-4794-9052-2145dcfc4c48"
BENEFITS = {"team": "68b94b96-18b7-4a6e-ba37-6959bcd5f7e6",   # licence-key benefits in Polar
            "pro": "8282adce-18a8-45b8-b50b-7a08349cc4c0",
            "enterprise": "25f8a995-e970-4a57-a9db-c5b23826cd12"}
CHECKOUT = {"pro": "https://buy.polar.sh/polar_cl_buRpG90vXmcnqbZq9JffFkeUCGAQgHeAO1yZs19Ixm4",
            "team": "https://buy.polar.sh/polar_cl_YCtrZ85fBdFu9W3hNIzDXRnG8SD7ScCYkxeHy3H0IVj"}
SITE = "https://dennisgbay22-rgb.github.io/rehearse/"
PORTAL = "https://polar.sh/rehearse/portal"  # where customers find their key
VALIDATE_URL = "https://api.polar.sh/v1/customer-portal/license-keys/validate"


def licence(ctx, private):
    """(plan, problem). Public repositories work without a key, on the free plan. What Pro and Team add always needs one."""
    plan, problem = signed_licence(ctx)
    if plan:
        return plan, None
    if not ctx.license_key:
        return (None, problem or "no key") if private or problem else ("free", None)
    url = ctx.env.get("REHEARSE_LICENSE_URL") or VALIDATE_URL
    reached = False
    for plan in ("team", "pro", "enterprise"):
        body = {"key": ctx.license_key, "organization_id": POLAR_ORG}
        if BENEFITS.get(plan):
            body["benefit_id"] = BENEFITS[plan]
        req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), method="POST",
                                     headers={"Content-Type": "application/json",
                                              "User-Agent": "rehearse/" + __version__})
        try:
            with _opener(url).open(req, timeout=15) as r:
                if r.status == 200:
                    return plan, None
        except urllib.error.HTTPError as e:
            if e.code in (400, 404, 422):
                reached = True
                continue
        except (urllib.error.URLError, OSError, ValueError):
            pass
    if reached:
        return None, "not valid"
    return "unverified", None  # Polar could not be reached: never block a team's work on our account


def signed_licence(ctx):
    """(plan, problem) from a signed Rehearse Enterprise licence. The Enterprise package checks it, with no network."""
    if not ((ctx.env.get("REHEARSE_LICENSE") or "").strip() or ctx.env.get("REHEARSE_LICENSE_FILE")):
        return None, None
    if plugins.ENTERPRISE not in plugins.load().names:
        return None, ("A signed licence needs the Rehearse Enterprise package: unpack it in the workflow, and name its "
                      "folder in the Action's `enterprise-path`.")
    check = importlib.import_module(plugins.ENTERPRISE + ".licence")
    try:
        lic = check.current()
        if lic is None:
            return None, None
        check.require(lic.features[0])  # GitHub comes with every Enterprise licence, so any feature it names will do
    except check.LicenceError as e:
        return None, str(e)
    return "enterprise", None
