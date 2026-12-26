"""Comprehensive unit tests and performance benchmark for math_engine.py."""

from __future__ import annotations

import math
from pathlib import Path
import sys
import time
import unittest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from math_engine import (
    DEFAULT_CURVE_POINTS,
    PipelineConfig,
    StickConfig,
    StickProcessor,
    build_curve_lut,
    compute_boost_zone_inner_radius,
    compute_inner_deadzone_center_polygon,
    compute_outer_boundary_polygon,
    eval_curve_lut,
    evaluate_custom_curve,
    get_axial_strip_halfwidth,
)


class TestMathEngine(unittest.TestCase):
    def _proc(self, cfg: StickConfig, rx: float, ry: float, dt: float = 0.001) -> tuple[float, float]:
        p = StickProcessor()
        lut = build_curve_lut(cfg)
        return p.process(rx, ry, cfg, lut, dt)

    def test_circle_deadzone_continuity_and_zero_jump(self) -> None:
        cfg = StickConfig(inner_shape="circle", inner_deadzone=0.10, outer_shape="circle")
        self.assertEqual(self._proc(cfg, 0.0, 0.0), (0.0, 0.0))
        self.assertEqual(self._proc(cfg, 0.10, 0.0), (0.0, 0.0))
        ox, oy = self._proc(cfg, 0.101, 0.0)
        self.assertGreater(ox, 0.0)
        self.assertLess(ox, 0.005)
        self.assertAlmostEqual(oy, 0.0, places=9)
        # Full deflection hits exactly 1.0
        fx, fy = self._proc(cfg, 1.0, 0.0)
        self.assertAlmostEqual(fx, 1.0, places=6)
        self.assertAlmostEqual(fy, 0.0, places=6)

        # Continuity sweep across 200 radial samples
        prev_r = 0.0
        for i in range(201):
            r = i / 200.0
            x, y = self._proc(cfg, r * math.cos(0.7), r * math.sin(0.7))
            cur_r = math.hypot(x, y)
            self.assertGreaterEqual(cur_r + 1e-9, prev_r)
            self.assertLess(cur_r - prev_r, 0.015)
            prev_r = cur_r

    def test_cross_axial_deadzone_snapping(self) -> None:
        cfg = StickConfig(inner_shape="cross", inner_deadzone=0.15, outer_shape="circle")
        # Near X axis inside Y axial deadzone -> Y snaps strictly to 0.0
        x, y = self._proc(cfg, 0.60, 0.12)
        self.assertGreater(x, 0.4)
        self.assertEqual(y, 0.0)
        # At cardinal edge -> 0.0, just past -> smooth start
        self.assertEqual(self._proc(cfg, 0.15, 0.0), (0.0, 0.0))
        ox, _ = self._proc(cfg, 0.152, 0.0)
        self.assertGreater(ox, 0.0)
        self.assertLess(ox, 0.005)
        self.assertAlmostEqual(get_axial_strip_halfwidth(cfg), 0.15, places=6)

    def test_hybrid_inner_deadzone_exact_cardinal_edge(self) -> None:
        for blend in (0.0, 0.25, 0.5, 0.75, 1.0):
            cfg = StickConfig(
                inner_shape="hybrid",
                inner_deadzone=0.18,
                inner_hybrid_blend=blend,
                outer_shape="circle",
            )
            # Inside/at cardinal threshold -> exact zero
            self.assertEqual(self._proc(cfg, 0.179, 0.0), (0.0, 0.0))
            self.assertEqual(self._proc(cfg, 0.18, 0.0), (0.0, 0.0))
            # Just beyond cardinal threshold -> smooth non-zero start
            ox, oy = self._proc(cfg, 0.182, 0.0)
            self.assertGreater(ox, 0.0)
            self.assertLess(ox, 0.02)
            self.assertAlmostEqual(oy, 0.0, places=9)
            # Full cardinal hits exact 1.0
            fx, fy = self._proc(cfg, 1.0, 0.0)
            self.assertAlmostEqual(fx, 1.0, places=6)
            self.assertAlmostEqual(fy, 0.0, places=6)

        poly_c = compute_inner_deadzone_center_polygon(
            StickConfig(inner_shape="circle", inner_deadzone=0.15)
        )
        poly_h = compute_inner_deadzone_center_polygon(
            StickConfig(inner_shape="hybrid", inner_deadzone=0.15, inner_hybrid_blend=0.5)
        )
        poly_x = compute_inner_deadzone_center_polygon(
            StickConfig(inner_shape="cross", inner_deadzone=0.15)
        )
        # At 45 deg, diagonal radius expands monotonically from circle -> hybrid -> square
        d_c = max(math.hypot(x, y) for x, y in poly_c)
        d_h = max(math.hypot(x, y) for x, y in poly_h)
        d_x = max(math.hypot(x, y) for x, y in poly_x)
        self.assertAlmostEqual(d_c, 0.15, places=3)
        self.assertGreater(d_h, d_c + 0.01)
        self.assertGreater(d_x, d_h + 0.01)
        self.assertAlmostEqual(d_x, 0.15 * math.sqrt(2.0), places=3)

    def test_outer_square_and_hybrid_scaling(self) -> None:
        d = 1.0 / math.sqrt(2.0)

        # Pure circle stays on unit circle
        c_cfg = StickConfig(inner_deadzone=0.0, outer_shape="circle")
        ox, oy = self._proc(c_cfg, d, d)
        self.assertAlmostEqual(ox, d, places=5)
        self.assertAlmostEqual(oy, d, places=5)

        # Pure square maps 45 deg on unit circle to (1.0, 1.0)
        s_cfg = StickConfig(inner_deadzone=0.0, outer_shape="square")
        ox, oy = self._proc(s_cfg, d, d)
        self.assertAlmostEqual(ox, 1.0, places=5)
        self.assertAlmostEqual(oy, 1.0, places=5)

        # Hybrid outer with blend=1.0 hits (1.0, 1.0) at outer rim, but stays near circle inside rim
        h_cfg = StickConfig(
            inner_deadzone=0.0,
            outer_shape="hybrid",
            square_blend=1.0,
            square_edge_width=0.35,
        )
        self.assertAlmostEqual(compute_boost_zone_inner_radius(h_cfg), 0.65, places=6)
        ox_rim, oy_rim = self._proc(h_cfg, d, d)
        self.assertAlmostEqual(ox_rim, 1.0, places=5)
        self.assertAlmostEqual(oy_rim, 1.0, places=5)

        # Inside inner boost threshold (r = 0.50 < 0.65), output is purely circular
        ox_mid, oy_mid = self._proc(h_cfg, 0.50 * d, 0.50 * d)
        self.assertAlmostEqual(math.hypot(ox_mid, oy_mid), 0.50, places=5)

        # Halfway through boost zone should be strictly between circle and square
        ox_b, oy_b = self._proc(h_cfg, 0.85 * d, 0.85 * d)
        self.assertGreater(math.hypot(ox_b, oy_b), 0.85 + 0.05)
        self.assertLess(math.hypot(ox_b, oy_b), 0.85 * math.sqrt(2.0))

        # Square edge width = 0.15 should boost less at r=0.80 than width=0.60
        narrow = StickConfig(inner_deadzone=0.0, outer_shape="hybrid", square_blend=1.0, square_edge_width=0.15)
        wide = StickConfig(inner_deadzone=0.0, outer_shape="hybrid", square_blend=1.0, square_edge_width=0.60)
        self.assertGreater(
            math.hypot(*self._proc(wide, 0.80 * d, 0.80 * d)),
            math.hypot(*self._proc(narrow, 0.80 * d, 0.80 * d)),
        )

    def test_independent_xy_outer_scaling_and_clamping(self) -> None:
        cfg = StickConfig(inner_deadzone=0.0, outer_shape="circle", x_outer_scale=0.80, y_outer_scale=1.25)
        x, y = self._proc(cfg, 1.0, 0.0)
        self.assertAlmostEqual(x, 0.80, places=6)
        self.assertAlmostEqual(y, 0.0, places=6)

        x2, y2 = self._proc(cfg, 0.0, 0.60)
        self.assertAlmostEqual(x2, 0.0, places=6)
        self.assertAlmostEqual(y2, 0.75, places=6)

        # Overflow clamps cleanly at 1.0
        _, y_max = self._proc(cfg, 0.0, 1.0)
        self.assertAlmostEqual(y_max, 1.0, places=6)

        poly = compute_outer_boundary_polygon(cfg, samples=96)
        self.assertLessEqual(max(abs(px) for px, _ in poly), 0.80 + 1e-6)
        self.assertAlmostEqual(max(abs(py) for _, py in poly), 1.0, places=5)

    def test_diagonal_stability_pulls_toward_45_and_preserves_cardinals(self) -> None:
        cfg = StickConfig(inner_deadzone=0.0, outer_shape="circle", diagonal_stability=1.0)
        # Cardinal preservation
        self.assertAlmostEqual(self._proc(cfg, 1.0, 0.0)[1], 0.0, places=7)
        self.assertAlmostEqual(self._proc(cfg, 0.0, 1.0)[0], 0.0, places=7)

        # Exact 45 deg fixed point
        d = 1.0 / math.sqrt(2.0)
        ox, oy = self._proc(cfg, d, d)
        self.assertAlmostEqual(math.atan2(oy, ox), math.pi / 4.0, places=6)

        # Slight offset from 45 deg near rim gets pulled closer to 45 deg
        ang_in = math.radians(38.0)
        rx, ry = math.cos(ang_in), math.sin(ang_in)
        ox, oy = self._proc(cfg, rx, ry)
        ang_out = math.atan2(oy, ox)
        self.assertGreater(ang_out, ang_in)
        self.assertLessEqual(ang_out, math.pi / 4.0)

        # Symmetric side above 45 deg
        ang_hi = math.radians(52.0)
        rx, ry = math.cos(ang_hi), math.sin(ang_hi)
        ox, oy = self._proc(cfg, rx, ry)
        ang_out_hi = math.atan2(oy, ox)
        self.assertLess(ang_out_hi, ang_hi)
        self.assertGreaterEqual(ang_out_hi, math.pi / 4.0)

        # Angle mapping is strictly monotonic across [0, pi/2]
        prev_ang = -1.0
        for deg in range(0, 91):
            a = math.radians(deg)
            ox, oy = self._proc(cfg, math.cos(a), math.sin(a))
            out_a = math.atan2(oy, ox)
            self.assertGreater(out_a, prev_ang)
            prev_ang = out_a

    def test_response_curves_power_and_custom_hermite(self) -> None:
        pow_cfg = StickConfig(curve_mode="power", curve_exponent=2.0)
        lut = build_curve_lut(pow_cfg)
        self.assertAlmostEqual(eval_curve_lut(lut, 0.0), 0.0, places=6)
        self.assertAlmostEqual(eval_curve_lut(lut, 0.5), 0.25, places=3)
        self.assertAlmostEqual(eval_curve_lut(lut, 1.0), 1.0, places=6)

        pts = ((0.25, 0.15), (0.50, 0.50), (0.75, 0.88))
        cust_cfg = StickConfig(curve_mode="custom", curve_points=pts)
        cust_lut = build_curve_lut(cust_cfg)
        # Passes accurately through control points
        for px, py in pts:
            self.assertAlmostEqual(evaluate_custom_curve(px, pts), py, places=4)
            self.assertAlmostEqual(eval_curve_lut(cust_lut, px), py, places=3)
        # Strictly non-decreasing across entire LUT
        for i in range(1, len(cust_lut)):
            self.assertGreaterEqual(cust_lut[i] + 1e-9, cust_lut[i - 1])

        # Serialization defaults
        parsed = StickConfig.from_dict({"curve_exponent": 99.0, "inner_deadzone": -1.0, "outer_deadzone": 0.90})
        self.assertEqual(parsed.curve_exponent, 3.0)
        self.assertEqual(parsed.inner_deadzone, 0.0)
        self.assertEqual(parsed.outer_deadzone, 0.50)
        self.assertEqual(parsed.curve_points, DEFAULT_CURVE_POINTS)

        # Outer deadzone reaches 1.00 early (0.10 saturates at 0.90 tilt)
        odz_cfg = StickConfig(inner_deadzone=0.0, outer_deadzone=0.10)
        odz_lut = build_curve_lut(odz_cfg)
        odz_proc = StickProcessor()
        self.assertAlmostEqual(odz_proc.process(0.45, 0.0, odz_cfg, odz_lut, 0.001)[0], 0.50, places=5)
        self.assertAlmostEqual(odz_proc.process(0.90, 0.0, odz_cfg, odz_lut, 0.001)[0], 1.00, places=5)
        self.assertAlmostEqual(odz_proc.process(1.00, 0.0, odz_cfg, odz_lut, 0.001)[0], 1.00, places=5)

    def test_smoothing_and_zero_lag_bypass(self) -> None:
        # Zero smoothing jumps instantaneously with zero lag
        raw_cfg = StickConfig(inner_deadzone=0.0, center_smoothing=0.0, outer_smoothing=0.0)
        proc = StickProcessor()
        lut = build_curve_lut(raw_cfg)
        self.assertEqual(proc.process(0.0, 0.0, raw_cfg, lut, 0.001), (0.0, 0.0))
        self.assertAlmostEqual(proc.process(0.8, 0.0, raw_cfg, lut, 0.001)[0], 0.8, places=6)
        self.assertFalse(proc.needs_convergence_tick(0.8, 0.0, raw_cfg))

        # Center smoothing damps step change near center
        c_cfg = StickConfig(inner_deadzone=0.0, center_smoothing=0.80, outer_smoothing=0.0)
        proc_c = StickProcessor()
        lut_c = build_curve_lut(c_cfg)
        proc_c.process(0.0, 0.0, c_cfg, lut_c, 0.001)
        x1, _ = proc_c.process(0.20, 0.0, c_cfg, lut_c, 0.002)
        self.assertGreater(x1, 0.0)
        self.assertLess(x1, 0.19)
        self.assertTrue(proc_c.needs_convergence_tick(0.20, 0.0, c_cfg))

        # Outer smoothing damps step change near rim
        o_cfg = StickConfig(inner_deadzone=0.0, center_smoothing=0.0, outer_smoothing=0.80)
        proc_o = StickProcessor()
        lut_o = build_curve_lut(o_cfg)
        proc_o.process(0.80, 0.0, o_cfg, lut_o, 0.001)
        x_rim, _ = proc_o.process(1.00, 0.0, o_cfg, lut_o, 0.002)
        self.assertGreater(x_rim, 0.80)
        self.assertLess(x_rim, 0.99)

        # Smoothing convergence compares against Stage 5 target (not raw input) when deadzone/scaling is active
        combo_cfg = StickConfig(
            inner_deadzone=0.10,
            outer_shape="hybrid",
            square_blend=0.85,
            y_outer_scale=1.15,
            center_smoothing=0.50,
            outer_smoothing=0.50,
        )
        proc_combo = StickProcessor()
        lut_combo = build_curve_lut(combo_cfg)
        for _ in range(120):
            proc_combo.process(0.60, 0.60, combo_cfg, lut_combo, 0.005)
        self.assertFalse(proc_combo.needs_convergence_tick(0.60, 0.60, combo_cfg))

    def test_cardinal_axis_snap_stall_and_flip_cancel(self) -> None:
        # Disabled bypass: exact identical output
        base_cfg = StickConfig(inner_deadzone=0.0, outer_shape="circle", cardinal_snap_enabled=False)
        snap_cfg = StickConfig(
            inner_deadzone=0.0,
            outer_shape="circle",
            cardinal_snap_enabled=True,
            cardinal_snap_threshold=0.85,
            cardinal_snap_h_deg=5.0,
            cardinal_snap_v_deg=3.0,
        )
        # Near horizontal at r = 0.95 (3 deg above +X)
        rx = 0.95 * math.cos(math.radians(3.0))
        ry = 0.95 * math.sin(math.radians(3.0))
        bx, by = self._proc(base_cfg, rx, ry)
        self.assertGreater(by, 0.04)

        # Horizontal Stall Assist snaps Y strictly to 0.0 on both +X and -X and preserves magnitude
        sx, sy = self._proc(snap_cfg, rx, ry)
        self.assertEqual(sy, 0.0)
        self.assertAlmostEqual(sx, 0.95, places=6)

        sx_l, sy_l = self._proc(snap_cfg, -rx, -ry)
        self.assertEqual(sy_l, 0.0)
        self.assertAlmostEqual(sx_l, -0.95, places=6)

        # Below activation threshold (center dribbling) stays 100% untouched
        rx_low = 0.85 * math.cos(math.radians(3.0))
        ry_low = 0.85 * math.sin(math.radians(3.0))
        self.assertEqual(self._proc(snap_cfg, rx_low, ry_low), self._proc(base_cfg, rx_low, ry_low))

        # Smooth 0.05 ramp-in between 0.85 and 0.90 (monotonically reducing |y| to 0.0, zero jump)
        prev_y = None
        for i in range(11):
            rm = 0.85 + 0.005 * i
            px = rm * math.cos(math.radians(3.0))
            py = rm * math.sin(math.radians(3.0))
            _, oy = self._proc(snap_cfg, px, py)
            if prev_y is not None:
                self.assertLessEqual(oy, prev_y + 1e-9)
            prev_y = oy
        self.assertEqual(prev_y, 0.0)

        # Smooth angular feathering outside h_deg (5 deg -> 11 deg)
        prev_ang = -1.0
        for deg in (4.0, 5.0, 6.5, 8.0, 9.5, 11.0, 12.0):
            ax_in = 0.95 * math.cos(math.radians(deg))
            ay_in = 0.95 * math.sin(math.radians(deg))
            ox, oy = self._proc(snap_cfg, ax_in, ay_in)
            ang_out = math.degrees(math.atan2(oy, ox))
            self.assertGreaterEqual(ang_out, prev_ang - 1e-9)
            prev_ang = ang_out
        # Past feather band (12 deg >= 5 + 6), output matches raw angle
        ox_far, oy_far = self._proc(snap_cfg, 0.95 * math.cos(math.radians(12.0)), 0.95 * math.sin(math.radians(12.0)))
        self.assertAlmostEqual(math.degrees(math.atan2(oy_far, ox_far)), 12.0, places=5)

        # Vertical Flip Cancel Assist snaps X strictly to 0.0 on both +Y and -Y
        vx = 0.95 * math.sin(math.radians(2.5))
        vy = 0.95 * math.cos(math.radians(2.5))
        vox, voy = self._proc(snap_cfg, vx, vy)
        self.assertEqual(vox, 0.0)
        self.assertAlmostEqual(voy, 0.95, places=6)

        vox_d, voy_d = self._proc(snap_cfg, -vx, -vy)
        self.assertEqual(vox_d, 0.0)
        self.assertAlmostEqual(voy_d, -0.95, places=6)

        # Vertical angle 0.0 disables vertical snap cleanly
        v_off = StickConfig(
            inner_deadzone=0.0,
            outer_shape="circle",
            cardinal_snap_enabled=True,
            cardinal_snap_threshold=0.85,
            cardinal_snap_h_deg=5.0,
            cardinal_snap_v_deg=0.0,
        )
        self.assertEqual(self._proc(v_off, vx, vy), self._proc(base_cfg, vx, vy))

        # Snap output stays strictly 0.0 even with hybrid outer & X/Y scaling
        scaled_cfg = StickConfig(
            inner_deadzone=0.05,
            outer_shape="hybrid",
            square_blend=0.90,
            square_edge_width=0.40,
            x_outer_scale=1.08,
            y_outer_scale=1.12,
            diagonal_stability=0.35,
            cardinal_snap_enabled=True,
            cardinal_snap_threshold=0.80,
            cardinal_snap_h_deg=5.0,
            cardinal_snap_v_deg=3.0,
        )
        _, sy_scaled = self._proc(scaled_cfg, 0.99 * math.cos(math.radians(3.0)), 0.99 * math.sin(math.radians(3.0)))
        self.assertEqual(sy_scaled, 0.0)

    def test_pipeline_performance_benchmark(self) -> None:
        cfg = StickConfig(
            inner_shape="hybrid",
            inner_deadzone=0.05,
            inner_hybrid_blend=0.25,
            outer_shape="hybrid",
            square_blend=0.85,
            square_edge_width=0.40,
            x_outer_scale=1.02,
            y_outer_scale=1.08,
            diagonal_stability=0.30,
            cardinal_snap_enabled=True,
            cardinal_snap_threshold=0.85,
            cardinal_snap_h_deg=5.0,
            cardinal_snap_v_deg=3.0,
            center_smoothing=0.0,
            outer_smoothing=0.0,
            curve_mode="custom",
            curve_points=((0.25, 0.22), (0.50, 0.54), (0.75, 0.84)),
        )
        pipe = PipelineConfig.build(cfg)
        proc = StickProcessor()
        n = 20_000
        samples = [(math.cos(i * 0.01), math.sin(i * 0.01)) for i in range(n)]

        t0 = time.perf_counter_ns()
        for rx, ry in samples:
            proc.process(rx, ry, pipe.left, pipe.left_lut, 0.001)
        avg_us = (time.perf_counter_ns() - t0) / 1000.0 / n
        self.assertLess(avg_us, 15.0, f"Average processing latency too high: {avg_us:.2f} us")

    def test_calibration_anti_deadzone_and_trigger_tuning(self) -> None:
        from math_engine import TriggerConfig, process_trigger_value

        # Calibration centers resting drift and expands short outer reach to 1.0
        cal_cfg = StickConfig(
            inner_deadzone=0.0,
            outer_shape="circle",
            center_offset_x=0.05,
            center_offset_y=-0.04,
            outer_reach_x=0.90,
            outer_reach_y=0.90,
        )
        cx, cy = self._proc(cal_cfg, 0.05, -0.04)
        self.assertAlmostEqual(cx, 0.0, places=6)
        self.assertAlmostEqual(cy, 0.0, places=6)
        fx, _ = self._proc(cal_cfg, 0.95, -0.04)
        self.assertAlmostEqual(fx, 1.0, places=5)

        # Anti-deadzone pushes tiny post-deadzone inputs out to anti_deadzone smoothly
        adz_cfg = StickConfig(inner_deadzone=0.05, outer_shape="circle", anti_deadzone=0.08)
        self.assertEqual(self._proc(adz_cfg, 0.04, 0.0), (0.0, 0.0))
        ax, _ = self._proc(adz_cfg, 0.055, 0.0)
        self.assertGreaterEqual(ax, 0.08)
        self.assertLess(ax, 0.12)

        # Trigger tuning: deadzone + hair-trigger
        raw_t = TriggerConfig()
        self.assertEqual(process_trigger_value(128, raw_t), 128)
        dz_t = TriggerConfig(inner_deadzone=0.10, outer_deadzone=0.10)
        self.assertEqual(process_trigger_value(20, dz_t), 0)
        self.assertEqual(process_trigger_value(235, dz_t), 255)
        hair_t = TriggerConfig(hair_trigger=True, hair_threshold=0.20)
        self.assertEqual(process_trigger_value(40, hair_t), 0)
        self.assertEqual(process_trigger_value(60, hair_t), 255)

        # Axis inversion (invert_x / invert_y)
        inv_cfg = StickConfig(inner_deadzone=0.0, outer_shape="circle", invert_x=True, invert_y=True)
        ix, iy = self._proc(inv_cfg, 0.6, -0.4)
        self.assertAlmostEqual(ix, -0.6, places=5)
        self.assertAlmostEqual(iy, 0.4, places=5)


if __name__ == "__main__":
    unittest.main()
