"""Run one check from ``ercot_mis.checks``; it writes its report under ``data/reports/<check>/`` and prints one line per day.

    uv run python scripts/check.py prices --day 2026-08-20      # every hour of a day
    uv run python scripts/check.py flows --day 2026-08-20
    uv run python scripts/check.py flows --all                  # every day with awards and a model
    uv run python scripts/check.py service_state --day 2026-08-20  # the day's worst hour of the price check, each branch's posted state changed
    uv run python scripts/check.py service_state --day 2026-08-20 --hour 15
    uv run python scripts/check.py outage_schedule --day 2026-12-11  # the day's posted branch states against the outage report's postings
    uv run python scripts/check.py injections                   # every day with awards
    uv run python scripts/check.py ldf --day 2026-09-30 --hour 19
    uv run python scripts/check.py network                      # latest monthly CRR model, latest DAM noon
    uv run python scripts/check.py register                     # one measurement per row of docs/assumptions.md
    uv run python scripts/check.py identity                     # how CRR and DAM keys line up (latest month, latest DAM noon)
    uv run python scripts/check.py crr_prices --month 2026-11-01  # the CRR auction's shadow prices on the monthly model
    uv run python scripts/check.py crr_prices --all             # every auction month with results and a model

The lines carry counts and quantiles, never names.
"""

from __future__ import annotations

import argparse
from datetime import date

import ercot_mis as em
from ercot_mis.checks import crr_prices, flows, identity, injections, ldf, network, outage_schedule, prices, register, service_state


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("check", choices=("prices", "flows", "service_state", "outage_schedule", "injections", "ldf", "network", "register", "identity", "crr_prices"))
    parser.add_argument("--day", type=date.fromisoformat, help="operating date (default: the newest day the check can run)")
    parser.add_argument("--hour", type=int, help="ldf: hour ending (default 12); service_state: hour ending (default: the hour whose median point misses most)")
    parser.add_argument("--month", type=date.fromisoformat, help="crr_prices: the auction month, as its first day (default: the newest with results and a model)")
    parser.add_argument("--all", action="store_true", help="prices, flows, service_state, crr_prices: every day or month the check can run")
    parser.add_argument("--crr", help="network, identity: CRR snapshot id")
    parser.add_argument("--dam", help="network, identity: DAM snapshot id")
    args = parser.parse_args()
    with em.open() as session:
        if args.check in ("prices", "flows"):
            module = prices if args.check == "prices" else flows
            available = prices.days_with_prices(session) if args.check == "prices" else flows.days_with_flows(session)
            for day in ([args.day] if args.day else available if args.all else available[-1:]):
                print(module.summary_line(day, module.run(session, day)), flush=True)
        elif args.check == "service_state":
            available = prices.days_with_prices(session)
            for day in ([args.day] if args.day else available if args.all else available[-1:]):
                print(service_state.summary_line(day, service_state.run(session, day, args.hour)), flush=True)
        elif args.check == "outage_schedule":
            available = prices.days_with_prices(session)
            for day in ([args.day] if args.day else available if args.all else available[-1:]):
                print(outage_schedule.summary_line(day, outage_schedule.run(session, day)), flush=True)
        elif args.check == "crr_prices":
            available = crr_prices.months_with_results(session)
            for month in ([args.month] if args.month else available if args.all else available[-1:]):
                print(crr_prices.summary_line(month, crr_prices.run(session, month)), flush=True)
        elif args.check == "injections":
            for day in [args.day] if args.day else injections.days(session):
                result = injections.run(session, day)
                print(f"injections {day}: {result.get('hours', 0)} hours, net MW p50 {result.get('net_mw', {}).get('p50_abs')}", flush=True)
        elif args.check == "ldf":
            hour = args.hour or 12
            result = ldf.run(session, args.day, hour)
            print(f"ldf {args.day} he{hour:02d}: {result.get('matched_substations')} substations, share diff {result.get('share_abs_diff')}")
        elif args.check == "network":
            newest = session.newest()
            crr, dam = args.crr or newest[0], args.dam or newest[1]
            for label, values in network.run(session, crr, dam)["sections"].items():
                print(f"{label}: " + ", ".join(f"{k}={v}" for k, v in values.items()))
        elif args.check == "identity":
            identity.run(session, args.crr, args.dam)
        else:
            for row_id, result in register.run(session).items():
                print(f"{row_id}: {result}", flush=True)


if __name__ == "__main__":
    main()
