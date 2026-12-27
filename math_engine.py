"""Pure-stdlib, ultra-low-latency stick processing math engine for HybriStick Linux.

Implements the 6-stage HybriDynamiX-parity stick pipeline:
  1. Inner deadzone shaping (Circle, Cross/Axial, Hybrid continuous blend) with zero-jump rescaling
  2. Response curve lookup (Power exponent or Fritsch-Carlson monotone cubic Hermite spline)
  3. Rim-weighted diagonal stability around 45 degrees (preserving cardinal axes)
  4. Outer boundary shaping (Circle, Square, Hybrid circle-to-square with configurable edge width)
  5. Independent X and Y outer axis scaling/clamping
  6. Selective center and outer-edge exponential smoothing (zero-lag bypass at 0.0)
"""

from __future__ import annotations

from dataclasses import dataclass, field
import math
from typing import Any

INNER_SHAPES = ("circle", "cross", "hybrid")
OUTER_SHAPES = ("circle", "square", "hybrid")
CURVE_MODES = ("power", "custom")

DEFAULT_CURVE_POINTS: tuple[tuple[float, float], ...] = (
    (0.25, 0.25),
    (0.50, 0.50),
    (0.75, 0.75),
)

_CURVE_LUT_SIZE = 513
_SQRT2 = math.sqrt(2.0)
_SNAP_FEATHER_DEG = 6.0


def _clamp(value: float, low: float, high: float) -> float:
    if value < low:
        return low
    if value > high:
        return high
    return value


def smoothstep(edge0: float, edge1: float, x: float) -> float:
    """Standard Hermite smoothstep interpolation returning [0.0, 1.0]."""
    if edge1 <= edge0:
        return 1.0 if x >= edge1 else 0.0
    t = _clamp((x - edge0) / (edge1 - edge0), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def sanitize_curve_points(
    raw_points: Any,
) -> tuple[tuple[float, float], ...]:
    """Validate and sort interior curve control points into strictly increasing X order."""
    if not isinstance(raw_points, (list, tuple)) or len(raw_points) == 0:
        return DEFAULT_CURVE_POINTS

    parsed: list[tuple[float, float]] = []
    for pt in raw_points:
        if not isinstance(pt, (list, tuple)) or len(pt) != 2:
            continue
        try:
            x = float(pt[0])
            y = float(pt[1])
        except (TypeError, ValueError):
            continue
        if not (math.isfinite(x) and math.isfinite(y)):
            continue
        parsed.append((_clamp(x, 0.02, 0.98), _clamp(y, 0.0, 1.0)))

    if not parsed:
        return DEFAULT_CURVE_POINTS

    parsed.sort(key=lambda p: p[0])
    # Ensure minimum spacing in X so spline intervals never degenerate.
    spaced: list[tuple[float, float]] = []
    min_gap = 0.02
    for x, y in parsed:
        if spaced and x <= spaced[-1][0] + min_gap:
            x = min(0.98, spaced[-1][0] + min_gap)
        if not spaced or x > spaced[-1][0] + 1e-4:
            spaced.append((round(x, 4), round(y, 4)))

    # If packing pushed later points past 0.98, re-spread gently from the right.
    for idx in range(len(spaced) - 2, -1, -1):
        if spaced[idx][0] > spaced[idx + 1][0] - min_gap:
            nx = max(0.02, spaced[idx + 1][0] - min_gap)
            spaced[idx] = (round(nx, 4), spaced[idx][1])

    return tuple(spaced) if spaced else DEFAULT_CURVE_POINTS


@dataclass(frozen=True)
class StickConfig:
    """Immutable tuning configuration for a single analog thumbstick."""

    inner_shape: str = "circle"
    inner_deadzone: float = 0.05
    inner_hybrid_blend: float = 0.0
    outer_deadzone: float = 0.0
    outer_shape: str = "circle"
    square_blend: float = 0.0
    square_edge_width: float = 0.35
    x_outer_scale: float = 1.0
    y_outer_scale: float = 1.0
    diagonal_stability: float = 0.0
    cardinal_snap_enabled: bool = False
    cardinal_snap_threshold: float = 0.85
    cardinal_snap_h_deg: float = 5.0
    cardinal_snap_v_deg: float = 3.0
    center_smoothing: float = 0.0
    outer_smoothing: float = 0.0
    curve_mode: str = "power"
    curve_exponent: float = 1.0
    use_separate_xy_curves: bool = False
    curve_exponent_x: float = 1.0
    curve_exponent_y: float = 1.0
    curve_points: tuple[tuple[float, float], ...] = DEFAULT_CURVE_POINTS
    anti_deadzone: float = 0.0
    center_offset_x: float = 0.0
    center_offset_y: float = 0.0
    outer_reach_x: float = 1.0
    outer_reach_y: float = 1.0
    reach_neg_x: float = 1.0
    reach_neg_y: float = 1.0
    sens_pos_x: float = 1.0
    sens_neg_x: float = 1.0
    sens_pos_y: float = 1.0
    sens_neg_y: float = 1.0
    rotation_deg: float = 0.0
    live_drift_guard: bool = False
    anti_snapback_enabled: bool = False
    anti_snapback_ms: float = 28.0
    anti_snapback_threshold: float = 0.38
    invert_x: bool = False
    invert_y: bool = False

    _tan_h: float = field(init=False, repr=False, compare=False)
    _tan_h_outer: float = field(init=False, repr=False, compare=False)
    _inv_tan_h_span: float = field(init=False, repr=False, compare=False)
    _tan_v: float = field(init=False, repr=False, compare=False)
    _tan_v_outer: float = field(init=False, repr=False, compare=False)
    _inv_tan_v_span: float = field(init=False, repr=False, compare=False)
    _eff_blend: float = field(init=False, repr=False, compare=False)
    _dz_a: float = field(init=False, repr=False, compare=False)
    _inv_1_minus_dz_a: float = field(init=False, repr=False, compare=False)
    _dz_r: float = field(init=False, repr=False, compare=False)
    _inv_1_minus_dz_r: float = field(init=False, repr=False, compare=False)
    _outer_dz: float = field(init=False, repr=False, compare=False)
    _inv_1_minus_outer_dz: float = field(init=False, repr=False, compare=False)
    _outer_mode: int = field(init=False, repr=False, compare=False)
    _sq_blend: float = field(init=False, repr=False, compare=False)
    _r_start: float = field(init=False, repr=False, compare=False)
    _inv_sq_w: float = field(init=False, repr=False, compare=False)
    _is_linear_power: bool = field(init=False, repr=False, compare=False)
    _exp_x: float = field(init=False, repr=False, compare=False)
    _exp_y: float = field(init=False, repr=False, compare=False)
    _has_smoothing: bool = field(init=False, repr=False, compare=False)
    _has_calibration: bool = field(init=False, repr=False, compare=False)
    _inv_reach_x: float = field(init=False, repr=False, compare=False)
    _inv_reach_y: float = field(init=False, repr=False, compare=False)
    _inv_reach_neg_x: float = field(init=False, repr=False, compare=False)
    _inv_reach_neg_y: float = field(init=False, repr=False, compare=False)
    _has_asym_sens: bool = field(init=False, repr=False, compare=False)
    _has_rotation: bool = field(init=False, repr=False, compare=False)
    _rot_cos: float = field(init=False, repr=False, compare=False)
    _rot_sin: float = field(init=False, repr=False, compare=False)
    _anti_dz: float = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        h_deg = _clamp(self.cardinal_snap_h_deg, 0.0, 15.0)
        if h_deg > 1e-6:
            tan_h = math.tan(math.radians(h_deg))
            tan_h_outer = math.tan(math.radians(h_deg + _SNAP_FEATHER_DEG))
            inv_tan_h_span = 1.0 / (tan_h_outer - tan_h)
        else:
            tan_h = 0.0
            tan_h_outer = 0.0
            inv_tan_h_span = 0.0

        v_deg = _clamp(self.cardinal_snap_v_deg, 0.0, 15.0)
        if v_deg > 1e-6:
            tan_v = math.tan(math.radians(v_deg))
            tan_v_outer = math.tan(math.radians(v_deg + _SNAP_FEATHER_DEG))
            inv_tan_v_span = 1.0 / (tan_v_outer - tan_v)
        else:
            tan_v = 0.0
            tan_v_outer = 0.0
            inv_tan_v_span = 0.0

        if self.inner_shape == "circle":
            eff_blend = 0.0
        elif self.inner_shape == "cross":
            eff_blend = 1.0
        else:
            eff_blend = _clamp(self.inner_hybrid_blend, 0.0, 1.0)

        dz = self.inner_deadzone
        if dz > 1e-6:
            dz_a = eff_blend * dz
            if dz_a < 1.0 - 1e-9:
                inv_a = 1.0 / (1.0 - dz_a)
                dz_r = (dz - dz_a) * inv_a
            else:
                inv_a = 1.0
                dz_r = 0.0
            inv_r = (1.0 / (1.0 - dz_r)) if dz_r < 1.0 - 1e-9 else 1.0
        else:
            dz_a = 0.0
            inv_a = 1.0
            dz_r = 0.0
            inv_r = 1.0

        if self.outer_shape == "circle":
            outer_mode = 0
        elif self.outer_shape == "square":
            outer_mode = 1
        else:
            outer_mode = 2
        sq_w = _clamp(self.square_edge_width, 0.05, 1.0)
        r_start = 1.0 - sq_w
        inv_sq_w = 1.0 / sq_w
        sq_blend = _clamp(self.square_blend, 0.0, 1.0)
        is_linear_power = (
            not self.use_separate_xy_curves
            and self.curve_mode == "power"
            and abs(self.curve_exponent - 1.0) < 1e-6
        )
        exp_x = _clamp(self.curve_exponent_x, 0.25, 3.00)
        exp_y = _clamp(self.curve_exponent_y, 0.25, 3.00)
        has_smoothing = self.center_smoothing > 1e-6 or self.outer_smoothing > 1e-6
        rx_cal = _clamp(self.outer_reach_x, 0.70, 1.10)
        ry_cal = _clamp(self.outer_reach_y, 0.70, 1.10)
        rnx_cal = _clamp(self.reach_neg_x, 0.70, 1.10)
        rny_cal = _clamp(self.reach_neg_y, 0.70, 1.10)
        has_cal = (
            abs(self.center_offset_x) > 1e-5
            or abs(self.center_offset_y) > 1e-5
            or abs(rx_cal - 1.0) > 1e-5
            or abs(ry_cal - 1.0) > 1e-5
            or abs(rnx_cal - 1.0) > 1e-5
            or abs(rny_cal - 1.0) > 1e-5
        )
        rot = _clamp(self.rotation_deg, -15.0, 15.0)
        has_rot = abs(rot) > 1e-5
        rot_rad = math.radians(rot)
        has_asym_sens = (
            abs(self.sens_pos_x - 1.0) > 1e-5
            or abs(self.sens_neg_x - 1.0) > 1e-5
            or abs(self.sens_pos_y - 1.0) > 1e-5
            or abs(self.sens_neg_y - 1.0) > 1e-5
        )
        anti_dz = _clamp(self.anti_deadzone, 0.0, 0.25)
        outer_dz = _clamp(self.outer_deadzone, 0.0, 0.50)
        inv_outer_dz = (1.0 / (1.0 - outer_dz)) if outer_dz > 1e-6 else 1.0

        object.__setattr__(self, "_tan_h", tan_h)
        object.__setattr__(self, "_tan_h_outer", tan_h_outer)
        object.__setattr__(self, "_inv_tan_h_span", inv_tan_h_span)
        object.__setattr__(self, "_tan_v", tan_v)
        object.__setattr__(self, "_tan_v_outer", tan_v_outer)
        object.__setattr__(self, "_inv_tan_v_span", inv_tan_v_span)
        object.__setattr__(self, "_eff_blend", eff_blend)
        object.__setattr__(self, "_dz_a", dz_a)
        object.__setattr__(self, "_inv_1_minus_dz_a", inv_a)
        object.__setattr__(self, "_dz_r", dz_r)
        object.__setattr__(self, "_inv_1_minus_dz_r", inv_r)
        object.__setattr__(self, "_outer_dz", outer_dz)
        object.__setattr__(self, "_inv_1_minus_outer_dz", inv_outer_dz)
        object.__setattr__(self, "_outer_mode", outer_mode)
        object.__setattr__(self, "_sq_blend", sq_blend)
        object.__setattr__(self, "_r_start", r_start)
        object.__setattr__(self, "_inv_sq_w", inv_sq_w)
        object.__setattr__(self, "_is_linear_power", is_linear_power)
        object.__setattr__(self, "_exp_x", exp_x)
        object.__setattr__(self, "_exp_y", exp_y)
        object.__setattr__(self, "_has_smoothing", has_smoothing)
        object.__setattr__(self, "_has_calibration", has_cal)
        object.__setattr__(self, "_inv_reach_x", 1.0 / rx_cal)
        object.__setattr__(self, "_inv_reach_y", 1.0 / ry_cal)
        object.__setattr__(self, "_inv_reach_neg_x", 1.0 / rnx_cal)
        object.__setattr__(self, "_inv_reach_neg_y", 1.0 / rny_cal)
        object.__setattr__(self, "_has_asym_sens", has_asym_sens)
        object.__setattr__(self, "_has_rotation", has_rot)
        object.__setattr__(self, "_rot_cos", math.cos(rot_rad))
        object.__setattr__(self, "_rot_sin", math.sin(rot_rad))
        object.__setattr__(self, "_anti_dz", anti_dz)

    def effective_inner_blend(self) -> float:
        """Return effective axial blend in [0.0, 1.0] for the active inner shape mode."""
        return self._eff_blend

    def to_dict(self) -> dict[str, Any]:
        """Serialize configuration to a JSON-compatible dictionary."""
        return {
            "inner_shape": self.inner_shape,
            "inner_deadzone": round(self.inner_deadzone, 4),
            "inner_hybrid_blend": round(self.inner_hybrid_blend, 4),
            "outer_deadzone": round(self.outer_deadzone, 4),
            "outer_shape": self.outer_shape,
            "square_blend": round(self.square_blend, 4),
            "square_edge_width": round(self.square_edge_width, 4),
            "x_outer_scale": round(self.x_outer_scale, 4),
            "y_outer_scale": round(self.y_outer_scale, 4),
            "diagonal_stability": round(self.diagonal_stability, 4),
            "cardinal_snap_enabled": bool(self.cardinal_snap_enabled),
            "cardinal_snap_threshold": round(self.cardinal_snap_threshold, 4),
            "cardinal_snap_h_deg": round(self.cardinal_snap_h_deg, 2),
            "cardinal_snap_v_deg": round(self.cardinal_snap_v_deg, 2),
            "center_smoothing": round(self.center_smoothing, 4),
            "outer_smoothing": round(self.outer_smoothing, 4),
            "curve_mode": self.curve_mode,
            "curve_exponent": round(self.curve_exponent, 4),
            "use_separate_xy_curves": bool(self.use_separate_xy_curves),
            "curve_exponent_x": round(self.curve_exponent_x, 4),
            "curve_exponent_y": round(self.curve_exponent_y, 4),
            "curve_points": [[round(x, 4), round(y, 4)] for x, y in self.curve_points],
            "anti_deadzone": round(self.anti_deadzone, 4),
            "center_offset_x": round(self.center_offset_x, 4),
            "center_offset_y": round(self.center_offset_y, 4),
            "outer_reach_x": round(self.outer_reach_x, 4),
            "outer_reach_y": round(self.outer_reach_y, 4),
            "reach_neg_x": round(self.reach_neg_x, 4),
            "reach_neg_y": round(self.reach_neg_y, 4),
            "sens_pos_x": round(self.sens_pos_x, 4),
            "sens_neg_x": round(self.sens_neg_x, 4),
            "sens_pos_y": round(self.sens_pos_y, 4),
            "sens_neg_y": round(self.sens_neg_y, 4),
            "rotation_deg": round(self.rotation_deg, 3),
            "live_drift_guard": bool(self.live_drift_guard),
            "anti_snapback_enabled": bool(self.anti_snapback_enabled),
            "anti_snapback_ms": round(self.anti_snapback_ms, 1),
            "anti_snapback_threshold": round(self.anti_snapback_threshold, 3),
            "invert_x": self.invert_x,
            "invert_y": self.invert_y,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> StickConfig:
        """Deserialize and clamp a StickConfig dictionary, filling defaults for missing keys."""
        if not isinstance(data, dict):
            return cls()

        def _f(key: str, default: float, low: float, high: float) -> float:
            raw = data.get(key, default)
            try:
                val = float(raw)
            except (TypeError, ValueError):
                return default
            if not math.isfinite(val):
                return default
            return _clamp(val, low, high)

        inner_shape = str(data.get("inner_shape", "circle")).lower()
        if inner_shape not in INNER_SHAPES:
            inner_shape = "circle"

        outer_shape = str(data.get("outer_shape", "circle")).lower()
        if outer_shape not in OUTER_SHAPES:
            outer_shape = "circle"

        curve_mode = str(data.get("curve_mode", "power")).lower()
        if curve_mode not in CURVE_MODES:
            curve_mode = "power"

        return cls(
            inner_shape=inner_shape,
            inner_deadzone=_f("inner_deadzone", 0.05, 0.0, 0.30),
            inner_hybrid_blend=_f("inner_hybrid_blend", 0.0, 0.0, 1.0),
            outer_deadzone=_f("outer_deadzone", 0.0, 0.0, 0.50),
            outer_shape=outer_shape,
            square_blend=_f("square_blend", 0.0, 0.0, 1.0),
            square_edge_width=_f("square_edge_width", 0.35, 0.05, 1.0),
            x_outer_scale=_f("x_outer_scale", 1.0, 0.50, 1.50),
            y_outer_scale=_f("y_outer_scale", 1.0, 0.50, 1.50),
            diagonal_stability=_f("diagonal_stability", 0.0, 0.0, 1.0),
            cardinal_snap_enabled=bool(data.get("cardinal_snap_enabled", False)),
            cardinal_snap_threshold=_f("cardinal_snap_threshold", 0.85, 0.50, 0.95),
            cardinal_snap_h_deg=_f("cardinal_snap_h_deg", 5.0, 0.0, 15.0),
            cardinal_snap_v_deg=_f("cardinal_snap_v_deg", 3.0, 0.0, 15.0),
            center_smoothing=_f("center_smoothing", 0.0, 0.0, 1.0),
            outer_smoothing=_f("outer_smoothing", 0.0, 0.0, 1.0),
            curve_mode=curve_mode,
            curve_exponent=_f("curve_exponent", 1.0, 0.25, 3.00),
            use_separate_xy_curves=bool(data.get("use_separate_xy_curves", False)),
            curve_exponent_x=_f("curve_exponent_x", 1.0, 0.25, 3.00),
            curve_exponent_y=_f("curve_exponent_y", 1.0, 0.25, 3.00),
            curve_points=sanitize_curve_points(data.get("curve_points")),
            anti_deadzone=_f("anti_deadzone", 0.0, 0.0, 0.25),
            center_offset_x=_f("center_offset_x", 0.0, -0.25, 0.25),
            center_offset_y=_f("center_offset_y", 0.0, -0.25, 0.25),
            outer_reach_x=_f("outer_reach_x", 1.0, 0.70, 1.10),
            outer_reach_y=_f("outer_reach_y", 1.0, 0.70, 1.10),
            reach_neg_x=_f("reach_neg_x", 1.0, 0.70, 1.10),
            reach_neg_y=_f("reach_neg_y", 1.0, 0.70, 1.10),
            sens_pos_x=_f("sens_pos_x", 1.0, 0.50, 1.50),
            sens_neg_x=_f("sens_neg_x", 1.0, 0.50, 1.50),
            sens_pos_y=_f("sens_pos_y", 1.0, 0.50, 1.50),
            sens_neg_y=_f("sens_neg_y", 1.0, 0.50, 1.50),
            rotation_deg=_f("rotation_deg", 0.0, -15.0, 15.0),
            live_drift_guard=bool(data.get("live_drift_guard", False)),
            anti_snapback_enabled=bool(data.get("anti_snapback_enabled", False)),
            anti_snapback_ms=_f("anti_snapback_ms", 28.0, 10.0, 60.0),
            anti_snapback_threshold=_f("anti_snapback_threshold", 0.38, 0.15, 0.65),
            invert_x=bool(data.get("invert_x", False)),
            invert_y=bool(data.get("invert_y", False)),
        )


def _compute_hermite_tangents(
    xs: list[float],
    ys: list[float],
) -> list[float]:
    """Compute Fritsch-Carlson monotone cubic Hermite tangents for spline knots."""
    n = len(xs)
    deltas: list[float] = []
    for k in range(n - 1):
        h = xs[k + 1] - xs[k]
        deltas.append((ys[k + 1] - ys[k]) / h if h > 1e-12 else 0.0)

    tangents = [0.0] * n
    tangents[0] = deltas[0]
    tangents[-1] = deltas[-1]

    for i in range(1, n - 1):
        d0 = deltas[i - 1]
        d1 = deltas[i]
        if d0 * d1 <= 0.0:
            tangents[i] = 0.0
        else:
            tangents[i] = 0.5 * (d0 + d1)

    for k in range(n - 1):
        dk = deltas[k]
        if abs(dk) < 1e-12:
            tangents[k] = 0.0
            tangents[k + 1] = 0.0
        else:
            a = tangents[k] / dk
            b = tangents[k + 1] / dk
            mag = math.hypot(a, b)
            if mag > 3.0:
                scale = 3.0 / mag
                tangents[k] = scale * a * dk
                tangents[k + 1] = scale * b * dk

    return tangents


def evaluate_custom_curve(
    x: float,
    curve_points: tuple[tuple[float, float], ...],
) -> float:
    """Evaluate the Fritsch-Carlson monotone cubic Hermite spline at x in [0, 1]."""
    xc = _clamp(x, 0.0, 1.0)
    if xc <= 0.0:
        return 0.0
    if xc >= 1.0:
        return 1.0

    pts = sanitize_curve_points(curve_points)
    xs = [0.0] + [p[0] for p in pts] + [1.0]
    ys = [0.0] + [p[1] for p in pts] + [1.0]
    tangents = _compute_hermite_tangents(xs, ys)

    seg = len(xs) - 2
    for k in range(len(xs) - 1):
        if xc <= xs[k + 1]:
            seg = k
            break

    h = xs[seg + 1] - xs[seg]
    if h <= 1e-12:
        return ys[seg]
    u = (xc - xs[seg]) / h
    u2 = u * u
    u3 = u2 * u
    h00 = 2.0 * u3 - 3.0 * u2 + 1.0
    h10 = u3 - 2.0 * u2 + u
    h01 = -2.0 * u3 + 3.0 * u2
    h11 = u3 - u2
    y = h00 * ys[seg] + h10 * h * tangents[seg] + h01 * ys[seg + 1] + h11 * h * tangents[seg + 1]
    return _clamp(y, 0.0, 1.0)


def build_curve_lut(cfg: StickConfig, size: int = _CURVE_LUT_SIZE) -> tuple[float, ...]:
    """Precompute a high-resolution response curve LUT for O(1) runtime evaluation."""
    n = max(2, int(size))
    denom = float(n - 1)
    if cfg.curve_mode == "custom":
        pts = sanitize_curve_points(cfg.curve_points)
        xs = [0.0] + [p[0] for p in pts] + [1.0]
        ys = [0.0] + [p[1] for p in pts] + [1.0]
        tangents = _compute_hermite_tangents(xs, ys)
        values: list[float] = []
        seg = 0
        last_seg = len(xs) - 2
        for i in range(n):
            m = i / denom
            if i == 0:
                values.append(0.0)
                continue
            if i == n - 1:
                values.append(1.0)
                continue
            while seg < last_seg and m > xs[seg + 1]:
                seg += 1
            h = xs[seg + 1] - xs[seg]
            if h <= 1e-12:
                values.append(ys[seg])
                continue
            u = (m - xs[seg]) / h
            u2 = u * u
            u3 = u2 * u
            h00 = 2.0 * u3 - 3.0 * u2 + 1.0
            h10 = u3 - 2.0 * u2 + u
            h01 = -2.0 * u3 + 3.0 * u2
            h11 = u3 - u2
            y = (
                h00 * ys[seg]
                + h10 * h * tangents[seg]
                + h01 * ys[seg + 1]
                + h11 * h * tangents[seg + 1]
            )
            values.append(_clamp(y, 0.0, 1.0))
        return tuple(values)

    exp_val = _clamp(cfg.curve_exponent, 0.25, 3.00)
    if abs(exp_val - 1.0) < 1e-6:
        return tuple(i / denom for i in range(n))
    return tuple(
        0.0 if i == 0 else (1.0 if i == n - 1 else (i / denom) ** exp_val)
        for i in range(n)
    )


def eval_curve_lut(lut: tuple[float, ...], magnitude: float) -> float:
    """Evaluate a precomputed LUT with O(1) linear interpolation."""
    if magnitude <= 0.0:
        return 0.0
    if magnitude >= 1.0:
        return lut[-1]
    last = len(lut) - 1
    pos = magnitude * last
    idx = int(pos)
    if idx >= last:
        return lut[last]
    frac = pos - idx
    v0 = lut[idx]
    return v0 + (lut[idx + 1] - v0) * frac


STALL_MODES = ("y_only", "xy")


@dataclass(frozen=True)
class StallSuppressorConfig:
    """Configuration for button-triggered Left Stick Y/XY suppression (stall & heli reset)."""

    enabled: bool = False
    button_code: int = -1
    button_name: str = ""
    mode: str = "y_only"
    duration_ms: float = 50.0
    active_while_held: bool = False
    swallow_button: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "enabled": bool(self.enabled),
            "button_code": int(self.button_code),
            "button_name": str(self.button_name),
            "mode": self.mode if self.mode in STALL_MODES else "y_only",
            "duration_ms": round(_clamp(self.duration_ms, 20.0, 150.0), 1),
            "active_while_held": bool(self.active_while_held),
            "swallow_button": bool(self.swallow_button),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> StallSuppressorConfig:
        if not isinstance(data, dict):
            return cls()
        try:
            btn_code = int(data.get("button_code", -1))
        except (TypeError, ValueError):
            btn_code = -1
        mode = str(data.get("mode", "y_only")).lower()
        if mode not in STALL_MODES:
            mode = "y_only"
        try:
            dur = float(data.get("duration_ms", 50.0))
        except (TypeError, ValueError):
            dur = 50.0
        if not math.isfinite(dur):
            dur = 50.0
        return cls(
            enabled=bool(data.get("enabled", False)),
            button_code=btn_code,
            button_name=str(data.get("button_name", "")).strip(),
            mode=mode,
            duration_ms=_clamp(dur, 20.0, 150.0),
            active_while_held=bool(data.get("active_while_held", False)),
            swallow_button=bool(data.get("swallow_button", False)),
        )


@dataclass(frozen=True)
class TriggerConfig:
    """Configuration for analog trigger deadzone, hair-trigger, and curve tuning."""

    inner_deadzone: float = 0.0
    outer_deadzone: float = 0.0
    hair_trigger: bool = False
    hair_threshold: float = 0.15
    curve_exponent: float = 1.0

    _is_raw: bool = field(init=False, repr=False, compare=False)
    _in_dz: float = field(init=False, repr=False, compare=False)
    _inv_span: float = field(init=False, repr=False, compare=False)
    _hair_thresh: float = field(init=False, repr=False, compare=False)
    _exp: float = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        in_dz = _clamp(self.inner_deadzone, 0.0, 0.45)
        out_dz = _clamp(self.outer_deadzone, 0.0, 0.45)
        span = max(0.05, 1.0 - in_dz - out_dz)
        hair_t = _clamp(self.hair_threshold, 0.02, 0.90)
        exp = _clamp(self.curve_exponent, 0.25, 3.00)
        is_raw = (
            in_dz <= 1e-6
            and out_dz <= 1e-6
            and not self.hair_trigger
            and abs(exp - 1.0) < 1e-6
        )
        object.__setattr__(self, "_is_raw", is_raw)
        object.__setattr__(self, "_in_dz", in_dz)
        object.__setattr__(self, "_inv_span", 1.0 / span)
        object.__setattr__(self, "_hair_thresh", hair_t)
        object.__setattr__(self, "_exp", exp)

    def to_dict(self) -> dict[str, Any]:
        return {
            "inner_deadzone": round(self.inner_deadzone, 4),
            "outer_deadzone": round(self.outer_deadzone, 4),
            "hair_trigger": bool(self.hair_trigger),
            "hair_threshold": round(self.hair_threshold, 4),
            "curve_exponent": round(self.curve_exponent, 4),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> TriggerConfig:
        if not isinstance(data, dict):
            return cls()

        def _f(key: str, default: float, lo: float, hi: float) -> float:
            try:
                v = float(data.get(key, default))
            except (TypeError, ValueError):
                return default
            return _clamp(v, lo, hi) if math.isfinite(v) else default

        return cls(
            inner_deadzone=_f("inner_deadzone", 0.0, 0.0, 0.45),
            outer_deadzone=_f("outer_deadzone", 0.0, 0.0, 0.45),
            hair_trigger=bool(data.get("hair_trigger", False)),
            hair_threshold=_f("hair_threshold", 0.15, 0.02, 0.90),
            curve_exponent=_f("curve_exponent", 1.0, 0.25, 3.00),
        )


def process_trigger_value(raw_0_255: int, cfg: TriggerConfig) -> int:
    """Process normalized [0, 255] trigger value through deadzone, hair-trigger, and curve."""
    if cfg._is_raw:
        return 0 if raw_0_255 <= 0 else (255 if raw_0_255 >= 255 else raw_0_255)
    norm = raw_0_255 * (1.0 / 255.0)
    if norm <= cfg._in_dz:
        return 0
    if cfg.hair_trigger:
        return 255 if norm >= cfg._hair_thresh else 0
    scaled = (norm - cfg._in_dz) * cfg._inv_span
    if scaled <= 0.0:
        return 0
    if scaled >= 1.0:
        return 255
    if abs(cfg._exp - 1.0) >= 1e-6:
        scaled = scaled ** cfg._exp
    return int(round(scaled * 255.0))


@dataclass(frozen=True)
class ModeShiftConfig:
    """Dual-Layer Action Set (A1): hold a button to swap to a secondary Left Stick layer."""

    enabled: bool = False
    trigger_code: int = -1
    left_stick: StickConfig = StickConfig()

    def to_dict(self) -> dict[str, Any]:
        return {
            "enabled": bool(self.enabled),
            "trigger_code": int(self.trigger_code),
            "left_stick": self.left_stick.to_dict(),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> ModeShiftConfig:
        if not isinstance(data, dict):
            return cls()
        try:
            code = int(data.get("trigger_code", -1))
        except (TypeError, ValueError):
            code = -1
        ls = data.get("left_stick")
        return cls(
            enabled=bool(data.get("enabled", False)),
            trigger_code=code,
            left_stick=StickConfig.from_dict(ls if isinstance(ls, dict) else None),
        )


@dataclass(frozen=True)
class ButtonChordConfig:
    """2-button chord binding (B1): press btn_a + btn_b together to trigger an action."""

    btn_a: int = 310  # LB
    btn_b: int = 314  # Select/Back
    action_type: str = "hud"  # "button" | "profile" | "hud" | "macro"
    action_value: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "btn_a": int(self.btn_a),
            "btn_b": int(self.btn_b),
            "action_type": str(self.action_type),
            "action_value": str(self.action_value),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> ButtonChordConfig:
        if not isinstance(data, dict):
            return cls()
        atype = str(data.get("action_type", "hud")).strip().lower()
        if atype not in ("button", "profile", "hud", "macro"):
            atype = "hud"
        try:
            ba = int(data.get("btn_a", 310))
            bb = int(data.get("btn_b", 314))
        except (TypeError, ValueError):
            ba, bb = 310, 314
        return cls(btn_a=ba, btn_b=bb, action_type=atype, action_value=str(data.get("action_value", "")))


@dataclass(frozen=True)
class PipelineConfig:
    """Immutable dual-stick runtime config with precompiled curve lookup tables."""

    left: StickConfig
    right: StickConfig
    right_stick_enabled: bool
    left_lut: tuple[float, ...]
    right_lut: tuple[float, ...]
    stall_suppressor: StallSuppressorConfig = StallSuppressorConfig()
    lt_trigger: TriggerConfig = TriggerConfig()
    rt_trigger: TriggerConfig = TriggerConfig()
    button_remaps: tuple[tuple[int, int], ...] = ()
    swap_sticks: bool = False
    mode_shift: ModeShiftConfig = ModeShiftConfig()
    shift_left_lut: tuple[float, ...] = ()
    button_chords: tuple[ButtonChordConfig, ...] = ()
    _remap_dict: dict[int, int] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "_remap_dict", dict(self.button_remaps))

    @classmethod
    def build(
        cls,
        left: StickConfig,
        right: StickConfig | None = None,
        right_stick_enabled: bool = False,
        stall_suppressor: StallSuppressorConfig | None = None,
        lt_trigger: TriggerConfig | None = None,
        rt_trigger: TriggerConfig | None = None,
        button_remaps: dict[int, int] | tuple[tuple[int, int], ...] | None = None,
        swap_sticks: bool = False,
        mode_shift: ModeShiftConfig | None = None,
        button_chords: tuple[ButtonChordConfig, ...] | list[ButtonChordConfig] | None = None,
    ) -> PipelineConfig:
        r_cfg = right if right is not None else StickConfig()
        s_cfg = stall_suppressor if stall_suppressor is not None else StallSuppressorConfig()
        lt_cfg = lt_trigger if lt_trigger is not None else TriggerConfig()
        rt_cfg = rt_trigger if rt_trigger is not None else TriggerConfig()
        ms_cfg = mode_shift if mode_shift is not None else ModeShiftConfig()
        chords = tuple(button_chords) if button_chords else ()
        if isinstance(button_remaps, dict):
            remaps = tuple(sorted((int(k), int(v)) for k, v in button_remaps.items()))
        elif isinstance(button_remaps, (tuple, list)):
            remaps = tuple(sorted((int(k), int(v)) for k, v in button_remaps))
        else:
            remaps = ()
        return cls(
            left=left,
            right=r_cfg,
            right_stick_enabled=bool(right_stick_enabled),
            left_lut=build_curve_lut(left),
            right_lut=build_curve_lut(r_cfg),
            stall_suppressor=s_cfg,
            lt_trigger=lt_cfg,
            rt_trigger=rt_cfg,
            button_remaps=remaps,
            swap_sticks=bool(swap_sticks),
            mode_shift=ms_cfg,
            shift_left_lut=build_curve_lut(ms_cfg.left_stick) if ms_cfg.enabled else (),
            button_chords=chords,
        )


def _apply_outer_and_scale(
    x: float,
    y: float,
    r: float,
    cfg: StickConfig,
) -> tuple[float, float]:
    """Apply Stage 4 (outer boundary shaping) and Stage 5 (independent X/Y scaling)."""
    outer_mode = cfg._outer_mode
    if r > 1e-9 and outer_mode != 0:
        ax = x if x >= 0.0 else -x
        ay = y if y >= 0.0 else -y
        max_ax = ax if ax >= ay else ay
        if max_ax > 1e-9:
            sq_factor = r / max_ax
            if outer_mode == 1:
                scale = sq_factor
            else:
                t = (r - cfg._r_start) * cfg._inv_sq_w
                if t <= 0.0:
                    edge_w = 0.0
                elif t >= 1.0:
                    edge_w = 1.0
                else:
                    edge_w = t * t * (3.0 - 2.0 * t)
                scale = 1.0 + (sq_factor - 1.0) * cfg._sq_blend * edge_w
            x *= scale
            y *= scale

    x *= cfg.x_outer_scale
    if x < -1.0:
        x = -1.0
    elif x > 1.0:
        x = 1.0
    y *= cfg.y_outer_scale
    if y < -1.0:
        y = -1.0
    elif y > 1.0:
        y = 1.0
    return (x, y)


def compute_post_deadzone_magnitude(rx: float, ry: float, cfg: StickConfig) -> float:
    """Compute the exact Stage 1 post-deadzone normalized magnitude in [0.0, 1.0]."""
    x = rx
    y = ry
    if cfg.inner_deadzone > 1e-6:
        dz_a = cfg._dz_a
        if dz_a > 1e-6:
            inv_a = cfg._inv_1_minus_dz_a
            ax = x if x >= 0.0 else -x
            ay = y if y >= 0.0 else -y
            x = math.copysign((ax - dz_a) * inv_a, x) if ax > dz_a + 1e-12 else 0.0
            y = math.copysign((ay - dz_a) * inv_a, y) if ay > dz_a + 1e-12 else 0.0
        dz_r = cfg._dz_r
        if dz_r > 1e-6:
            r1 = math.hypot(x, y)
            if r1 <= dz_r + 1e-12:
                return 0.0
            r = (r1 - dz_r) * cfg._inv_1_minus_dz_r
            if cfg._outer_dz > 1e-6:
                r *= cfg._inv_1_minus_outer_dz
            return 1.0 if r > 1.0 else r
    r = math.hypot(x, y)
    if cfg._outer_dz > 1e-6:
        r *= cfg._inv_1_minus_outer_dz
    return 1.0 if r > 1.0 else r


class StickProcessor:
    """Stateful single-stick processor holding only previous output for selective smoothing."""

    __slots__ = (
        "_prev_x",
        "_prev_y",
        "_target_x",
        "_target_y",
        "_has_prev",
        "_drift_x",
        "_drift_y",
        "_drift_anchor_x",
        "_drift_anchor_y",
        "_drift_still_s",
        "_snap_armed",
        "_snap_dir_x",
        "_snap_dir_y",
        "_snap_blank_rem_s",
    )

    def __init__(self) -> None:
        self._prev_x: float = 0.0
        self._prev_y: float = 0.0
        self._target_x: float = 0.0
        self._target_y: float = 0.0
        self._has_prev: bool = False
        self._drift_x: float = 0.0
        self._drift_y: float = 0.0
        self._drift_anchor_x: float = 0.0
        self._drift_anchor_y: float = 0.0
        self._drift_still_s: float = 0.0
        self._snap_armed: bool = False
        self._snap_dir_x: float = 0.0
        self._snap_dir_y: float = 0.0
        self._snap_blank_rem_s: float = 0.0

    def reset(self) -> None:
        """Clear internal smoothing, live drift guard & anti-snapback state."""
        self._prev_x = 0.0
        self._prev_y = 0.0
        self._target_x = 0.0
        self._target_y = 0.0
        self._has_prev = False
        self._drift_x = 0.0
        self._drift_y = 0.0
        self._drift_anchor_x = 0.0
        self._drift_anchor_y = 0.0
        self._drift_still_s = 0.0
        self._snap_armed = False
        self._snap_dir_x = 0.0
        self._snap_dir_y = 0.0
        self._snap_blank_rem_s = 0.0

    def needs_convergence_tick(self, target_x: float, target_y: float, cfg: StickConfig) -> bool:
        """Return True while smoothing output has not yet settled onto target."""
        if not cfg._has_smoothing or not self._has_prev:
            return False
        dx = self._prev_x - self._target_x
        dy = self._prev_y - self._target_y
        return (dx * dx + dy * dy) > 2.25e-6

    def process(
        self,
        rx: float,
        ry: float,
        cfg: StickConfig,
        lut: tuple[float, ...],
        dt: float = 0.001,
    ) -> tuple[float, float]:
        """Run the full 6-stage pipeline on raw normalized (rx, ry) in [-1.0, 1.0]."""
        _hypot = math.hypot
        _copysign = math.copysign
        x = rx
        y = ry

        # Stage 0: Optional center-drift, per-direction reach, Live Drift Guard (A5) & Rotation (A3).
        if cfg.live_drift_guard:
            if _hypot(x, y) < 0.12:
                if _hypot(x - self._drift_anchor_x, y - self._drift_anchor_y) < 0.015:
                    self._drift_still_s += dt if dt > 0.0 else 0.002
                    if self._drift_still_s >= 1.5:
                        self._drift_x += (x - self._drift_x) * 0.08
                        self._drift_y += (y - self._drift_y) * 0.08
                else:
                    self._drift_anchor_x = x
                    self._drift_anchor_y = y
                    self._drift_still_s = 0.0
            else:
                self._drift_still_s = 0.0
            x -= self._drift_x
            y -= self._drift_y

        if cfg._has_calibration:
            dx_c = x - cfg.center_offset_x
            dy_c = y - cfg.center_offset_y
            x = dx_c * (cfg._inv_reach_x if dx_c >= 0.0 else cfg._inv_reach_neg_x)
            y = dy_c * (cfg._inv_reach_y if dy_c >= 0.0 else cfg._inv_reach_neg_y)
            if x < -1.0:
                x = -1.0
            elif x > 1.0:
                x = 1.0
            if y < -1.0:
                y = -1.0
            elif y > 1.0:
                y = 1.0

        if cfg._has_rotation:
            c_r = cfg._rot_cos
            s_r = cfg._rot_sin
            x, y = (x * c_r - y * s_r), (x * s_r + y * c_r)

        # Stage 0.5: Anti-Snapback Filter (suppresses spring rebound spikes after rapid release).
        if cfg.anti_snapback_enabled:
            r_raw = _hypot(x, y)
            dt_s = dt if dt > 0.0 else 0.001
            if r_raw >= 0.70:
                self._snap_armed = True
                self._snap_dir_x = x / r_raw
                self._snap_dir_y = y / r_raw
                self._snap_blank_rem_s = 0.0
            else:
                dot = x * self._snap_dir_x + y * self._snap_dir_y
                if self._snap_armed and (r_raw < 0.18 or dot < 0.0):
                    self._snap_armed = False
                    self._snap_blank_rem_s = cfg.anti_snapback_ms * 0.001
                if self._snap_blank_rem_s > 0.0:
                    self._snap_blank_rem_s = max(0.0, self._snap_blank_rem_s - dt_s)
                    if self._snap_blank_rem_s > 0.0 and r_raw > 0.0 and dot < 0.0:
                        if r_raw <= cfg.anti_snapback_threshold:
                            x = 0.0
                            y = 0.0
                        else:
                            # Intentional full opposite flick — cancel blanking immediately
                            self._snap_blank_rem_s = 0.0

        # Stage 1: Inner deadzone shaping (exact zero-jump Circle / Cross / Hybrid).
        if cfg.inner_deadzone > 1e-6:
            dz_a = cfg._dz_a
            if dz_a > 1e-6:
                inv_a = cfg._inv_1_minus_dz_a
                ax = x if x >= 0.0 else -x
                ay = y if y >= 0.0 else -y
                x = _copysign((ax - dz_a) * inv_a, x) if ax > dz_a + 1e-12 else 0.0
                y = _copysign((ay - dz_a) * inv_a, y) if ay > dz_a + 1e-12 else 0.0

            dz_r = cfg._dz_r
            if dz_r > 1e-6:
                r1 = _hypot(x, y)
                if r1 <= dz_r + 1e-12:
                    x = 0.0
                    y = 0.0
                else:
                    scale = (r1 - dz_r) * cfg._inv_1_minus_dz_r / r1
                    x *= scale
                    y *= scale

        if cfg._outer_dz > 1e-6:
            inv_odz = cfg._inv_1_minus_outer_dz
            x *= inv_odz
            y *= inv_odz

        r = _hypot(x, y)
        if r > 1.0:
            inv_r = 1.0 / r
            x *= inv_r
            y *= inv_r
            r = 1.0
        r_post_dz = r

        # Stage 2: Response curve lookup (G2 separate X/Y power curves or radial LUT).
        if r > 1e-9:
            if cfg.use_separate_xy_curves:
                ax_c = x if x >= 0.0 else -x
                ay_c = y if y >= 0.0 else -y
                if ax_c > 1e-9 and abs(cfg._exp_x - 1.0) >= 1e-6:
                    x = _copysign(ax_c ** cfg._exp_x, x)
                if ay_c > 1e-9 and abs(cfg._exp_y - 1.0) >= 1e-6:
                    y = _copysign(ay_c ** cfg._exp_y, y)
                r = _hypot(x, y)
            elif not cfg._is_linear_power:
                if r >= 1.0:
                    r_curved = lut[-1]
                else:
                    last = len(lut) - 1
                    pos = r * last
                    idx = int(pos)
                    if idx >= last:
                        r_curved = lut[last]
                    else:
                        v0 = lut[idx]
                        r_curved = v0 + (lut[idx + 1] - v0) * (pos - idx)
                s = r_curved / r
                x *= s
                y *= s
                r = r_curved

        # Stage 2.5: Anti-deadzone (compensates in-game minimum deadzone without jump).
        if r > 1e-9 and cfg._anti_dz > 1e-6:
            r_anti = cfg._anti_dz + r * (1.0 - cfg._anti_dz)
            s_a = r_anti / r
            x *= s_a
            y *= s_a
            r = r_anti

        # Stage 3: Rim-weighted diagonal stability around 45 degrees.
        if cfg.diagonal_stability > 1e-6 and r > 0.50:
            t_rim = (r - 0.50) * (1.0 / 0.45)
            rim_w = 1.0 if t_rim >= 1.0 else (t_rim * t_rim * (3.0 - 2.0 * t_rim))
            if rim_w > 1e-9:
                ax = x if x >= 0.0 else -x
                ay = y if y >= 0.0 else -y
                phi = math.atan2(ay, ax)
                s2 = math.sin(2.0 * phi)
                phi_new = phi + 0.20 * cfg.diagonal_stability * rim_w * math.sin(4.0 * phi) * (s2 * s2)
                x = _copysign(r * math.cos(phi_new), x)
                y = _copysign(r * math.sin(phi_new), y)

        # Stage 3.5: Zero-trig Cardinal Axis Snap (Stall & Flip Cancel).
        if cfg.cardinal_snap_enabled and r_post_dz > cfg.cardinal_snap_threshold and r > 1e-9:
            t = (r_post_dz - cfg.cardinal_snap_threshold) * 20.0
            mag_w = 1.0 if t >= 1.0 else (t * t * (3.0 - 2.0 * t))
            ax = x if x >= 0.0 else -x
            ay = y if y >= 0.0 else -y
            if ax >= ay:
                tan_h = cfg._tan_h
                if tan_h > 0.0 and ax > 1e-9:
                    slope = ay / ax
                    if slope <= tan_h:
                        if mag_w >= 1.0:
                            y = 0.0
                            x = _copysign(r, x)
                        else:
                            y *= 1.0 - mag_w
                            rem = r * r - y * y
                            x = _copysign(math.sqrt(rem) if rem > 0.0 else 0.0, x)
                    elif slope < cfg._tan_h_outer:
                        u = (slope - tan_h) * cfg._inv_tan_h_span
                        ang_snap = (1.0 - u) * (1.0 - u)
                        y *= 1.0 - mag_w * ang_snap
                        rem = r * r - y * y
                        x = _copysign(math.sqrt(rem) if rem > 0.0 else 0.0, x)
            else:
                tan_v = cfg._tan_v
                if tan_v > 0.0 and ay > 1e-9:
                    slope = ax / ay
                    if slope <= tan_v:
                        if mag_w >= 1.0:
                            x = 0.0
                            y = _copysign(r, y)
                        else:
                            x *= 1.0 - mag_w
                            rem = r * r - x * x
                            y = _copysign(math.sqrt(rem) if rem > 0.0 else 0.0, y)
                    elif slope < cfg._tan_v_outer:
                        u = (slope - tan_v) * cfg._inv_tan_v_span
                        ang_snap = (1.0 - u) * (1.0 - u)
                        x *= 1.0 - mag_w * ang_snap
                        rem = r * r - x * x
                        y = _copysign(math.sqrt(rem) if rem > 0.0 else 0.0, y)

        # Stages 4 & 5: Outer boundary shaping + independent X/Y outer scaling.
        outer_mode = cfg._outer_mode
        if r > 1e-9 and outer_mode != 0:
            ax = x if x >= 0.0 else -x
            ay = y if y >= 0.0 else -y
            max_ax = ax if ax >= ay else ay
            if max_ax > 1e-9:
                sq_factor = r / max_ax
                if outer_mode == 1:
                    scale = sq_factor
                else:
                    t_sq = (r - cfg._r_start) * cfg._inv_sq_w
                    if t_sq <= 0.0:
                        edge_w = 0.0
                    elif t_sq >= 1.0:
                        edge_w = 1.0
                    else:
                        edge_w = t_sq * t_sq * (3.0 - 2.0 * t_sq)
                    scale = 1.0 + (sq_factor - 1.0) * cfg._sq_blend * edge_w
                x *= scale
                y *= scale

        if cfg._has_asym_sens:
            x *= cfg.x_outer_scale * (cfg.sens_pos_x if x >= 0.0 else cfg.sens_neg_x)
            y *= cfg.y_outer_scale * (cfg.sens_pos_y if y >= 0.0 else cfg.sens_neg_y)
        else:
            x *= cfg.x_outer_scale
            y *= cfg.y_outer_scale
        if x < -1.0:
            x = -1.0
        elif x > 1.0:
            x = 1.0
        if y < -1.0:
            y = -1.0
        elif y > 1.0:
            y = 1.0

        if cfg.invert_x:
            x = -x
        if cfg.invert_y:
            y = -y

        self._target_x = x
        self._target_y = y

        # Stage 6: Selective center & outer edge exponential smoothing (zero-lag bypass at 0.0).
        if not cfg._has_smoothing:
            self._prev_x = x
            self._prev_y = y
            self._has_prev = True
            return (x, y)

        r_out = _hypot(x, y)
        if r_out > 1.0:
            r_out = 1.0
        tc = r_out * 2.0
        w_c = 0.0 if tc >= 1.0 else (1.0 - tc * tc * (3.0 - 2.0 * tc))
        to = (r_out - 0.60) * 2.5
        if to <= 0.0:
            w_o = 0.0
        elif to >= 1.0:
            w_o = 1.0
        else:
            w_o = to * to * (3.0 - 2.0 * to)
        strength = cfg.center_smoothing * w_c + cfg.outer_smoothing * w_o
        if strength > 0.99:
            strength = 0.99

        if strength <= 1e-6 or not self._has_prev:
            self._prev_x = x
            self._prev_y = y
            self._has_prev = True
            return (x, y)

        dt_c = 0.0002 if dt < 0.0002 else (0.05 if dt > 0.05 else dt)
        tau = 0.040 * (strength ** 1.5)
        alpha = 1.0 - math.exp(-dt_c / tau)
        xs = self._prev_x + alpha * (x - self._prev_x)
        ys = self._prev_y + alpha * (y - self._prev_y)
        if x == 0.0 and y == 0.0 and (xs * xs + ys * ys) < 4e-6:
            xs = 0.0
            ys = 0.0

        self._prev_x = xs
        self._prev_y = ys
        return (xs, ys)


def compute_inner_deadzone_center_polygon(
    cfg: StickConfig,
    samples_per_quadrant: int = 24,
) -> list[tuple[float, float]]:
    """Return exact (x, y) polygon vertices of the central deadzone boundary in [-1, 1]."""
    dz = cfg.inner_deadzone
    if dz <= 1e-6:
        return []

    eff_blend = cfg.effective_inner_blend()
    dz_a = eff_blend * dz
    dz_r = (dz - dz_a) / (1.0 - dz_a) if dz_a < 1.0 - 1e-9 else 0.0
    inv_a = 1.0 / (1.0 - dz_a) if dz_a < 1.0 - 1e-9 else 1.0

    total = max(4, int(samples_per_quadrant)) * 4
    pts: list[tuple[float, float]] = []

    for i in range(total):
        theta = (2.0 * math.pi * i) / total
        ct = math.cos(theta)
        st = math.sin(theta)
        ac = abs(ct)
        as_ = abs(st)

        if eff_blend <= 1e-6:
            rho = dz
        elif eff_blend >= 1.0 - 1e-6:
            max_cs = max(ac, as_)
            rho = dz / max_cs if max_cs > 1e-9 else dz
        else:
            # Binary search exact ray distance where post-axial magnitude equals dz_r.
            lo = dz
            hi = min(1.0, _SQRT2 * dz)
            if dz_r <= 1e-9:
                rho = hi
            else:
                for _ in range(28):
                    mid = 0.5 * (lo + hi)
                    xa = (mid * ac - dz_a) * inv_a if mid * ac > dz_a else 0.0
                    ya = (mid * as_ - dz_a) * inv_a if mid * as_ > dz_a else 0.0
                    if math.hypot(xa, ya) < dz_r:
                        lo = mid
                    else:
                        hi = mid
                rho = 0.5 * (lo + hi)

        pts.append((rho * ct, rho * st))

    return pts


def get_axial_strip_halfwidth(cfg: StickConfig) -> float:
    """Return half-width of the axial deadzone snap arms (0.0 for pure Circle)."""
    if cfg.inner_deadzone <= 1e-6:
        return 0.0
    return cfg.effective_inner_blend() * cfg.inner_deadzone


def compute_outer_boundary_polygon(
    cfg: StickConfig,
    samples: int = 180,
) -> list[tuple[float, float]]:
    """Return exact mapped outer boundary for unit-circle physical input through Stages 4 & 5."""
    n = max(16, int(samples))
    pts: list[tuple[float, float]] = []
    for i in range(n):
        theta = (2.0 * math.pi * i) / n
        ux = math.cos(theta)
        uy = math.sin(theta)
        ox, oy = _apply_outer_and_scale(ux, uy, 1.0, cfg)
        pts.append((ox, oy))
    return pts


def compute_boost_zone_inner_radius(cfg: StickConfig) -> float | None:
    """Return inner radius where the hybrid square boost zone begins, or None if inactive."""
    if cfg.outer_shape != "hybrid" or cfg.square_blend <= 1e-6:
        return None
    return 1.0 - _clamp(cfg.square_edge_width, 0.05, 1.0)
