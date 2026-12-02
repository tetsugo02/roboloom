"""Home pose choices and live motion estimates shared by the operator interfaces."""

from __future__ import annotations

from collections.abc import Mapping

from ..config import RobotConfig
from ..control.homing import available_homes
from .models import HomeOption


def _aggregate_home_estimate(
    status: dict[str, dict], pose_by_follower: Mapping[str, str]
) -> tuple[str, float | None, float | None, bool]:
    worst: dict = {}
    eta: float | None = None
    over_timeout = False
    for follower, pose in pose_by_follower.items():
        estimates = status.get(follower, {}).get("fields", {}).get("home_estimates")
        estimate = estimates.get(pose) if isinstance(estimates, dict) else None
        if not isinstance(estimate, dict):
            continue
        over_timeout |= estimate.get("over_timeout") is True
        candidate = estimate.get("eta_s")
        if isinstance(candidate, int | float) and (eta is None or candidate > eta):
            worst, eta = estimate, candidate
    distance = worst.get("dist")
    return (
        str(worst.get("worst_joint") or ""),
        distance if isinstance(distance, int | float) else None,
        eta,
        over_timeout,
    )


def home_details(
    cfg: RobotConfig, status: dict[str, dict]
) -> tuple[tuple[HomeOption, ...], str]:
    valid, invalid, default = available_homes(cfg)
    homes = {
        name: spec
        for owner in cfg.controllers.values()
        for name, spec in owner.homes.items()
    }
    options: list[HomeOption] = []
    if homes and not default:
        worst_joint, dist, eta, over_timeout = _aggregate_home_estimate(
            status, {name: spec.pose.name for name, spec in homes.items()}
        )
        options.append(
            HomeOption(
                "",
                default=True,
                worst_joint=worst_joint,
                dist=dist,
                eta_s=eta,
                over_timeout=over_timeout,
            )
        )
    for name in valid:
        worst_joint, dist, eta, over_timeout = _aggregate_home_estimate(
            status, dict.fromkeys(homes, name)
        )
        options.append(
            HomeOption(
                name,
                default=name == default,
                worst_joint=worst_joint,
                dist=dist,
                eta_s=eta,
                over_timeout=over_timeout,
            )
        )
    options.extend(
        HomeOption(name, valid=False, reason=reason) for name, reason in invalid.items()
    )
    moves = [
        f"{name} ({len(cfg.followers[name].joint_names)} joints)"
        for owner in cfg.controllers.values()
        for name in owner.homes
    ]
    leaders = dict.fromkeys(
        pair.source.name
        for owner in cfg.controllers.values()
        for pair in (owner, *owner.nested())
        if pair.source is not None
        and getattr(pair.source, "actuated", False)
        and getattr(pair, "leader_pose", None) is not None
        and pair.follower.name in owner.homes
    )
    return tuple(options), " + ".join([*moves, *leaders])
