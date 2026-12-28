#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Absolute Solver — experimental statevector quantum computer simulator for J.

CRITICAL SECURITY RESTRICTION:
  • This module is LOCKED against autonomous execution.
  • Neither the J core (j_core.py), nor bots (Discord/Telegram/WhatsApp), nor background loops,
    nor `j_launcher.py start all` can start this module on their own.
  • Running quantum circuits and starting the local service are allowed ONLY with real
    OS Administrator privileges (Windows Administrator / POSIX root) and when no autonomous
    context flags (J_AUTONOMOUS_CONTEXT / J_CORE_CHILD) are set.

Usage (from an elevated Administrator console):
  python j_quantum.py status                 — check lock status (no Admin required)
  python j_quantum.py serve                  — start local service on 127.0.0.1:J_SOLVER_PORT
  python j_quantum.py bell [phi+|phi-|psi+|psi-]
  python j_quantum.py ghz [n]
  python j_quantum.py teleport [theta] [phi]
  python j_quantum.py dj [constant0|constant1|balanced] [n]
  python j_quantum.py bv <secret>
  python j_quantum.py grover <bitstring>
  python j_quantum.py qft <bitstring>
  python j_quantum.py qpe [phase_0..1] [precision]
  python j_quantum.py shor [N]
  python j_quantum.py vqe [hx] [hz] [jzz]
  python j_quantum.py qaoa [edges: 0-1,1-2,2-3,3-0]
  python j_quantum.py bb84 [length] [eve]
  python j_quantum.py superdense [00|01|10|11]
  python j_quantum.py qec [bit|phase] [qubit_0..2]
  python j_quantum.py qwalk [steps]
  python j_quantum.py qrng [bits]
  python j_quantum.py solve "<boolean_formula>"
  python j_quantum.py run "<n> | H 0; CX 0 1; M"
  python j_quantum.py reg <new|gate|state|measure|noise|list|reset|drop> ...
  python j_quantum.py world [status|scan|spawn|cool|reset]
  python j_quantum.py bench [max_n]
"""
from __future__ import annotations

import ast
import atexit
import bisect
import cmath
import ctypes
import hmac
import json
import math
import os
import random
import re
import secrets
import signal
import sys
import threading
import time
import urllib.error
import urllib.request
from fractions import Fraction
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable

from j_paths import atomic_write_json, data_dir

HOST = "127.0.0.1"
DEFAULT_PORT = 8775
DEFAULT_MAX_QUBITS = 12
HARD_MAX_QUBITS = 14
SOLVER_VERSION = "2.0.0"
EXIT_ACCESS_DENIED = 13
MAX_BODY = 1 * 1024 * 1024
MAX_WORKSPACES = 16

_TRUE_VALS = {"1", "true", "yes", "on"}
_AUDIT_LOCK = threading.RLock()
_INV_SQRT2 = 1.0 / math.sqrt(2.0)


class SolverError(RuntimeError):
    """Error during quantum protocol execution or circuit parsing."""


class AdminAccessError(PermissionError):
    """Launch or execution denied: OS Administrator privileges are required."""


class AutonomousLaunchError(PermissionError):
    """Launch denied: autonomous context detected (prohibited by Absolute Solver policy)."""


def solver_port() -> int:
    raw = os.environ.get("J_SOLVER_PORT", str(DEFAULT_PORT)).strip()
    try:
        p = int(raw or DEFAULT_PORT)
        return p if 1 <= p <= 65535 else DEFAULT_PORT
    except ValueError:
        return DEFAULT_PORT


def max_qubits() -> int:
    raw = os.environ.get("J_SOLVER_MAX_QUBITS", str(DEFAULT_MAX_QUBITS)).strip()
    try:
        n = int(raw or DEFAULT_MAX_QUBITS)
    except ValueError:
        n = DEFAULT_MAX_QUBITS
    return max(1, min(HARD_MAX_QUBITS, n))


def session_path() -> Path:
    return data_dir() / "run" / "solver.session"


def pid_path() -> Path:
    return data_dir() / "run" / "solver.pid"


def audit_log_path() -> Path:
    return data_dir() / "logs" / "solver_audit.log"


# ==========================================================================
# OS Administrator privilege gate and security audit (no bypasses)
# ==========================================================================

def is_os_admin() -> bool:
    """Returns True only when running with actual OS Administrator privileges."""
    try:
        if os.name == "nt":
            return bool(ctypes.windll.shell32.IsUserAnAdmin())
        if hasattr(os, "geteuid"):
            return os.geteuid() == 0
    except Exception:
        return False
    return False


def is_autonomous_launch() -> bool:
    """Returns True if the process or call is marked as autonomous / spawned by J core."""
    for key in ("J_AUTONOMOUS_CONTEXT", "J_CORE_CHILD"):
        if os.environ.get(key, "").strip().lower() in _TRUE_VALS:
            return True
    return False


def audit_event(action: str, detail: str = "") -> None:
    """Writes a security audit event without recording secret tokens."""
    line = f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {action}"
    if detail:
        clean = " ".join(str(detail).splitlines())[:240]
        line += f" | {clean}"
    line += "\n"
    path = audit_log_path()
    with _AUDIT_LOCK:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as fh:
                fh.write(line)
        except OSError:
            pass


def require_admin_access(reason: str = "execute") -> None:
    """Strict gate checked before any Absolute Solver initialization or execution."""
    if is_autonomous_launch():
        audit_event("BLOCKED_AUTONOMOUS", f"reason={reason}")
        raise AutonomousLaunchError(
            "Absolute Solver is locked: autonomous or background launch from the J core is prohibited. "
            "Launch this module manually from an elevated OS Administrator console."
        )
    if not is_os_admin():
        audit_event("BLOCKED_NON_ADMIN", f"reason={reason}")
        raise AdminAccessError(
            "Absolute Solver is locked: OS Administrator privileges are required "
            "(non-admin or autonomous startup is not allowed)."
        )


# ==========================================================================
# Safe parsers for angles, circuit DSL, and boolean oracles
# ==========================================================================

_ANGLE_CONSTS = {"pi": math.pi, "tau": math.tau, "e": math.e}


def _eval_angle_ast(node: ast.AST) -> float:
    if isinstance(node, ast.Expression):
        return _eval_angle_ast(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
        return float(node.value)
    if isinstance(node, ast.Name):
        if node.id in _ANGLE_CONSTS:
            return _ANGLE_CONSTS[node.id]
        raise SolverError(f"Unknown constant in angle expression: {node.id}")
    if isinstance(node, ast.UnaryOp):
        val = _eval_angle_ast(node.operand)
        if isinstance(node.op, ast.UAdd):
            return +val
        if isinstance(node.op, ast.USub):
            return -val
        raise SolverError("Unsupported unary operator in angle expression")
    if isinstance(node, ast.BinOp):
        left = _eval_angle_ast(node.left)
        right = _eval_angle_ast(node.right)
        if isinstance(node.op, ast.Add):
            return left + right
        if isinstance(node.op, ast.Sub):
            return left - right
        if isinstance(node.op, ast.Mult):
            return left * right
        if isinstance(node.op, ast.Div):
            if right == 0:
                raise SolverError("Division by zero in angle expression")
            return left / right
        raise SolverError("Unsupported operator in angle expression")
    raise SolverError("Invalid angle expression")


def _parse_angle(expr: str) -> float:
    text = (expr or "").strip()
    if not text:
        raise SolverError("Empty angle expression")
    try:
        tree = ast.parse(text, mode="eval")
    except SyntaxError as exc:
        raise SolverError(f"Syntax error in angle {expr!r}: {exc.msg}") from exc
    val = _eval_angle_ast(tree)
    if not math.isfinite(val):
        raise SolverError("Angle must be a finite number")
    return val


def _compile_boolean_oracle(expr: str, max_vars: int) -> tuple[list[str], Callable[[dict[str, int]], bool]]:
    text = (expr or "").strip()
    if not text:
        raise SolverError("Empty boolean formula")
    try:
        tree = ast.parse(text, mode="eval")
    except SyntaxError as exc:
        raise SolverError(f"Syntax error in formula: {exc.msg}") from exc

    names: list[str] = []
    seen: set[str] = set()

    def _validate(node: ast.AST) -> None:
        if isinstance(node, ast.Expression):
            _validate(node.body)
            return
        if isinstance(node, ast.BoolOp) and isinstance(node.op, (ast.And, ast.Or)):
            for v in node.values:
                _validate(v)
            return
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.Not, ast.Invert)):
            _validate(node.operand)
            return
        if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.BitAnd, ast.BitOr, ast.BitXor)):
            _validate(node.left)
            _validate(node.right)
            return
        if isinstance(node, ast.Compare) and len(node.ops) == 1 and isinstance(node.ops[0], (ast.Eq, ast.NotEq)):
            _validate(node.left)
            _validate(node.comparators[0])
            return
        if isinstance(node, ast.Name):
            if node.id not in seen:
                seen.add(node.id)
                names.append(node.id)
            return
        if isinstance(node, ast.Constant) and isinstance(node.value, (bool, int)):
            if int(node.value) in (0, 1):
                return
            raise SolverError("Only boolean constants 0/1/True/False are allowed")
        raise SolverError(f"Disallowed construct in boolean formula: {type(node).__name__}")

    _validate(tree)
    if not names:
        raise SolverError("Formula must contain at least one variable")
    if len(names) > max_vars:
        raise SolverError(f"Too many variables ({len(names)} > limit {max_vars})")

    def _eval(node: ast.AST, env: dict[str, int]) -> bool:
        if isinstance(node, ast.Expression):
            return _eval(node.body, env)
        if isinstance(node, ast.Name):
            return bool(env[node.id])
        if isinstance(node, ast.Constant):
            return bool(node.value)
        if isinstance(node, ast.UnaryOp):
            return not _eval(node.operand, env)
        if isinstance(node, ast.BoolOp):
            if isinstance(node.op, ast.And):
                return all(_eval(v, env) for v in node.values)
            return any(_eval(v, env) for v in node.values)
        if isinstance(node, ast.BinOp):
            a = _eval(node.left, env)
            b = _eval(node.right, env)
            if isinstance(node.op, ast.BitAnd):
                return a and b
            if isinstance(node.op, ast.BitOr):
                return a or b
            return a ^ b
        if isinstance(node, ast.Compare):
            a = _eval(node.left, env)
            b = _eval(node.comparators[0], env)
            return (a == b) if isinstance(node.ops[0], ast.Eq) else (a != b)
        raise SolverError("Internal error evaluating boolean formula")

    return names, lambda env: _eval(tree, env)


# ==========================================================================
# Statevector quantum register simulator
# ==========================================================================

class QuantumRegister:
    """Exact n-qubit statevector quantum register simulator."""

    def __init__(self, n_qubits: int, *, max_n: int | None = None) -> None:
        limit = max_qubits() if max_n is None else max(1, min(HARD_MAX_QUBITS, int(max_n)))
        if not isinstance(n_qubits, int) or n_qubits < 1 or n_qubits > limit:
            raise SolverError(f"Qubit count must be between 1 and {limit}, got: {n_qubits}")
        self.n = n_qubits
        self.dim = 1 << n_qubits
        self.state: list[complex] = [0j] * self.dim
        self.state[0] = 1.0 + 0j

    def reset(self) -> "QuantumRegister":
        self.state = [0j] * self.dim
        self.state[0] = 1.0 + 0j
        return self

    def _bit(self, q: int) -> int:
        if not isinstance(q, int) or q < 0 or q >= self.n:
            raise SolverError(f"Qubit index out of range [0..{self.n - 1}]: {q}")
        return 1 << (self.n - 1 - q)

    def _check_distinct(self, *qs: int) -> None:
        for q in qs:
            self._bit(q)
        if len(set(qs)) != len(qs):
            raise SolverError(f"Qubits in a multi-qubit gate must be distinct: {qs}")

    def _apply_1q(self, q: int, u00: complex, u01: complex, u10: complex, u11: complex) -> None:
        bit = self._bit(q)
        st = self.state
        step = bit << 1
        for base in range(0, self.dim, step):
            for i0 in range(base, base + bit):
                i1 = i0 | bit
                a0 = st[i0]
                a1 = st[i1]
                st[i0] = u00 * a0 + u01 * a1
                st[i1] = u10 * a0 + u11 * a1

    # --- Single-qubit gates ---
    def i(self, q: int) -> "QuantumRegister":
        self._bit(q)
        return self

    def x(self, q: int) -> "QuantumRegister":
        self._apply_1q(q, 0j, 1 + 0j, 1 + 0j, 0j)
        return self

    def y(self, q: int) -> "QuantumRegister":
        self._apply_1q(q, 0j, -1j, 1j, 0j)
        return self

    def z(self, q: int) -> "QuantumRegister":
        self._apply_1q(q, 1 + 0j, 0j, 0j, -1 + 0j)
        return self

    def h(self, q: int) -> "QuantumRegister":
        k = _INV_SQRT2
        self._apply_1q(q, k, k, k, -k)
        return self

    def s(self, q: int) -> "QuantumRegister":
        self._apply_1q(q, 1 + 0j, 0j, 0j, 1j)
        return self

    def sdg(self, q: int) -> "QuantumRegister":
        self._apply_1q(q, 1 + 0j, 0j, 0j, -1j)
        return self

    def t(self, q: int) -> "QuantumRegister":
        self._apply_1q(q, 1 + 0j, 0j, 0j, cmath.exp(1j * math.pi / 4.0))
        return self

    def tdg(self, q: int) -> "QuantumRegister":
        self._apply_1q(q, 1 + 0j, 0j, 0j, cmath.exp(-1j * math.pi / 4.0))
        return self

    def sx(self, q: int) -> "QuantumRegister":
        self._apply_1q(q, 0.5 + 0.5j, 0.5 - 0.5j, 0.5 - 0.5j, 0.5 + 0.5j)
        return self

    def sxdg(self, q: int) -> "QuantumRegister":
        self._apply_1q(q, 0.5 - 0.5j, 0.5 + 0.5j, 0.5 + 0.5j, 0.5 - 0.5j)
        return self

    def p(self, q: int, phi: float) -> "QuantumRegister":
        self._apply_1q(q, 1 + 0j, 0j, 0j, cmath.exp(1j * phi))
        return self

    def rx(self, q: int, theta: float) -> "QuantumRegister":
        c = math.cos(theta / 2.0)
        s = -1j * math.sin(theta / 2.0)
        self._apply_1q(q, c, s, s, c)
        return self

    def ry(self, q: int, theta: float) -> "QuantumRegister":
        c = math.cos(theta / 2.0)
        s = math.sin(theta / 2.0)
        self._apply_1q(q, c, -s, s, c)
        return self

    def rz(self, q: int, theta: float) -> "QuantumRegister":
        self._apply_1q(q, cmath.exp(-0.5j * theta), 0j, 0j, cmath.exp(0.5j * theta))
        return self

    def u3(self, q: int, theta: float, phi: float, lam: float) -> "QuantumRegister":
        c = math.cos(theta / 2.0)
        s = math.sin(theta / 2.0)
        u00 = complex(c)
        u01 = -cmath.exp(1j * lam) * s
        u10 = cmath.exp(1j * phi) * s
        u11 = cmath.exp(1j * (phi + lam)) * c
        self._apply_1q(q, u00, u01, u10, u11)
        return self

    # --- Multi-qubit gates ---
    def cx(self, c: int, t: int) -> "QuantumRegister":
        self._check_distinct(c, t)
        c_bit, t_bit = self._bit(c), self._bit(t)
        st = self.state
        for idx in range(self.dim):
            if (idx & c_bit) and not (idx & t_bit):
                j = idx | t_bit
                st[idx], st[j] = st[j], st[idx]
        return self

    cnot = cx

    def cy(self, c: int, t: int) -> "QuantumRegister":
        self._check_distinct(c, t)
        c_bit, t_bit = self._bit(c), self._bit(t)
        st = self.state
        for idx in range(self.dim):
            if (idx & c_bit) and not (idx & t_bit):
                j = idx | t_bit
                a0, a1 = st[idx], st[j]
                st[idx] = -1j * a1
                st[j] = 1j * a0
        return self

    def cz(self, c: int, t: int) -> "QuantumRegister":
        self._check_distinct(c, t)
        mask = self._bit(c) | self._bit(t)
        st = self.state
        for idx in range(self.dim):
            if (idx & mask) == mask:
                st[idx] = -st[idx]
        return self

    def cp(self, c: int, t: int, phi: float) -> "QuantumRegister":
        self._check_distinct(c, t)
        mask = self._bit(c) | self._bit(t)
        factor = cmath.exp(1j * phi)
        st = self.state
        for idx in range(self.dim):
            if (idx & mask) == mask:
                st[idx] *= factor
        return self

    def crz(self, c: int, t: int, theta: float) -> "QuantumRegister":
        self._check_distinct(c, t)
        c_bit, t_bit = self._bit(c), self._bit(t)
        p0 = cmath.exp(-0.5j * theta)
        p1 = cmath.exp(0.5j * theta)
        st = self.state
        for idx in range(self.dim):
            if idx & c_bit:
                st[idx] *= p1 if (idx & t_bit) else p0
        return self

    def swap(self, q1: int, q2: int) -> "QuantumRegister":
        self._check_distinct(q1, q2)
        b1, b2 = self._bit(q1), self._bit(q2)
        st = self.state
        for idx in range(self.dim):
            if (idx & b1) and not (idx & b2):
                j = (idx ^ b1) | b2
                st[idx], st[j] = st[j], st[idx]
        return self

    def rxx(self, q1: int, q2: int, theta: float) -> "QuantumRegister":
        self._check_distinct(q1, q2)
        b1, b2 = self._bit(q1), self._bit(q2)
        flip = b1 | b2
        c = math.cos(theta / 2.0)
        s = -1j * math.sin(theta / 2.0)
        st = self.state
        for idx in range(self.dim):
            if not (idx & b1):
                j = idx ^ flip
                a, b = st[idx], st[j]
                st[idx] = c * a + s * b
                st[j] = s * a + c * b
        return self

    def rzz(self, q1: int, q2: int, theta: float) -> "QuantumRegister":
        self._check_distinct(q1, q2)
        b1, b2 = self._bit(q1), self._bit(q2)
        even = cmath.exp(-0.5j * theta)
        odd = cmath.exp(0.5j * theta)
        st = self.state
        for idx in range(self.dim):
            bit_par = bool(idx & b1) ^ bool(idx & b2)
            st[idx] *= odd if bit_par else even
        return self

    def ccx(self, c1: int, c2: int, t: int) -> "QuantumRegister":
        self._check_distinct(c1, c2, t)
        c_mask = self._bit(c1) | self._bit(c2)
        t_bit = self._bit(t)
        st = self.state
        for idx in range(self.dim):
            if (idx & c_mask) == c_mask and not (idx & t_bit):
                j = idx | t_bit
                st[idx], st[j] = st[j], st[idx]
        return self

    toffoli = ccx

    def ccz(self, c1: int, c2: int, c3: int) -> "QuantumRegister":
        self._check_distinct(c1, c2, c3)
        mask = self._bit(c1) | self._bit(c2) | self._bit(c3)
        st = self.state
        for idx in range(self.dim):
            if (idx & mask) == mask:
                st[idx] = -st[idx]
        return self

    def cswap(self, c: int, t1: int, t2: int) -> "QuantumRegister":
        self._check_distinct(c, t1, t2)
        c_bit, b1, b2 = self._bit(c), self._bit(t1), self._bit(t2)
        st = self.state
        for idx in range(self.dim):
            if (idx & c_bit) and (idx & b1) and not (idx & b2):
                j = (idx ^ b1) | b2
                st[idx], st[j] = st[j], st[idx]
        return self

    def mcx(self, controls: list[int], target: int) -> "QuantumRegister":
        if not controls:
            return self.x(target)
        self._check_distinct(*controls, target)
        c_mask = 0
        for c in controls:
            c_mask |= self._bit(c)
        t_bit = self._bit(target)
        st = self.state
        for idx in range(self.dim):
            if (idx & c_mask) == c_mask and not (idx & t_bit):
                j = idx | t_bit
                st[idx], st[j] = st[j], st[idx]
        return self

    def mcz(self, controls: list[int], target: int) -> "QuantumRegister":
        if not controls:
            return self.z(target)
        self._check_distinct(*controls, target)
        mask = self._bit(target)
        for c in controls:
            mask |= self._bit(c)
        st = self.state
        for idx in range(self.dim):
            if (idx & mask) == mask:
                st[idx] = -st[idx]
        return self

    # --- Noise channels (Kraus evolution) ---
    def apply_noise(self, q: int, channel: str, p: float, rng=None) -> str:
        self._bit(q)
        if not (0.0 <= p <= 1.0):
            raise SolverError("Noise probability p must be in [0.0, 1.0]")
        ch = (channel or "").strip().lower()
        gen = rng if rng is not None else secrets.SystemRandom()
        r = gen.random()
        if ch == "bitflip":
            if r < p:
                self.x(q)
                return "X"
            return "I"
        if ch == "phaseflip":
            if r < p:
                self.z(q)
                return "Z"
            return "I"
        if ch == "depolarize":
            if r < p / 3.0:
                self.x(q)
                return "X"
            if r < 2.0 * p / 3.0:
                self.y(q)
                return "Y"
            if r < p:
                self.z(q)
                return "Z"
            return "I"
        if ch == "amplitude_damp":
            bit = self._bit(q)
            st = self.state
            p1 = 0.0
            for idx, amp in enumerate(st):
                if idx & bit:
                    p1 += amp.real * amp.real + amp.imag * amp.imag
            prob_jump = min(1.0, max(0.0, p * p1))
            step = bit << 1
            if r < prob_jump and prob_jump > 1e-18:
                inv = math.sqrt(p) / math.sqrt(prob_jump)
                for base in range(0, self.dim, step):
                    for i0 in range(base, base + bit):
                        st[i0] = inv * st[i0 | bit]
                        st[i0 | bit] = 0j
                return "K1_jump"
            prob_stay = max(1e-18, 1.0 - prob_jump)
            inv_stay = 1.0 / math.sqrt(prob_stay)
            damp = math.sqrt(max(0.0, 1.0 - p))
            for base in range(0, self.dim, step):
                for i0 in range(base, base + bit):
                    st[i0] *= inv_stay
                    st[i0 | bit] *= damp * inv_stay
            return "K0_damp"
        raise SolverError("Supported noise channels: bitflip, phaseflip, depolarize, amplitude_damp")

    # --- Measurements, observables, and quantum metrics ---
    def probabilities(self) -> list[float]:
        return [a.real * a.real + a.imag * a.imag for a in self.state]

    def prob_map(self, threshold: float = 1e-6) -> dict[str, float]:
        probs = self.probabilities()
        fmt = f"0{self.n}b"
        out = {format(i, fmt): round(p, 8) for i, p in enumerate(probs) if p >= threshold}
        return dict(sorted(out.items(), key=lambda kv: (-kv[1], kv[0])))

    def expect_z(self, q: int) -> float:
        bit = self._bit(q)
        res = 0.0
        for idx, amp in enumerate(self.state):
            p = amp.real * amp.real + amp.imag * amp.imag
            res += -p if (idx & bit) else p
        return res

    def expect_x(self, q: int) -> float:
        return self.bloch_vector(q)["x"]

    def expect_zz(self, q1: int, q2: int) -> float:
        self._check_distinct(q1, q2)
        b1, b2 = self._bit(q1), self._bit(q2)
        res = 0.0
        for idx, amp in enumerate(self.state):
            p = amp.real * amp.real + amp.imag * amp.imag
            odd = bool(idx & b1) ^ bool(idx & b2)
            res += -p if odd else p
        return res

    def measure_qubit(self, q: int, rng=None) -> int:
        bit = self._bit(q)
        st = self.state
        p1 = 0.0
        for idx, amp in enumerate(st):
            if idx & bit:
                p1 += amp.real * amp.real + amp.imag * amp.imag
        p1 = min(1.0, max(0.0, p1))
        gen = rng if rng is not None else secrets.SystemRandom()
        outcome = 1 if gen.random() < p1 else 0
        norm_sq = p1 if outcome == 1 else (1.0 - p1)
        inv_norm = 1.0 / math.sqrt(norm_sq) if norm_sq > 1e-18 else 0.0
        for idx in range(self.dim):
            has_bit = 1 if (idx & bit) else 0
            if has_bit != outcome:
                st[idx] = 0j
            else:
                st[idx] *= inv_norm
        return outcome

    def sample(self, shots: int = 1024, rng=None) -> dict[str, int]:
        if shots < 1 or shots > 100_000:
            raise SolverError("Number of shots must be between 1 and 100000")
        probs = self.probabilities()
        cdf: list[float] = []
        acc = 0.0
        for p in probs:
            acc += p
            cdf.append(acc)
        if acc <= 0:
            raise SolverError("Statevector has zero norm")
        cdf[-1] = acc
        gen = rng if rng is not None else secrets.SystemRandom()
        counts: dict[str, int] = {}
        fmt = f"0{self.n}b"
        max_idx = self.dim - 1
        for _ in range(shots):
            r = gen.random() * acc
            idx = min(max_idx, bisect.bisect_left(cdf, r))
            label = format(idx, fmt)
            counts[label] = counts.get(label, 0) + 1
        return dict(sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])))

    def bloch_vector(self, q: int) -> dict[str, float]:
        bit = self._bit(q)
        st = self.state
        rho00 = 0.0
        rho11 = 0.0
        rho01 = 0j
        step = bit << 1
        for base in range(0, self.dim, step):
            for i0 in range(base, base + bit):
                a0 = st[i0]
                a1 = st[i0 | bit]
                rho00 += a0.real * a0.real + a0.imag * a0.imag
                rho11 += a1.real * a1.real + a1.imag * a1.imag
                rho01 += a0 * a1.conjugate()
        x = 2.0 * rho01.real
        y = -2.0 * rho01.imag
        z = rho00 - rho11
        purity = rho00 * rho00 + rho11 * rho11 + 2.0 * (rho01.real * rho01.real + rho01.imag * rho01.imag)
        return {
            "x": round(x, 6),
            "y": round(y, 6),
            "z": round(z, 6),
            "purity": round(min(1.0, max(0.0, purity)), 6),
            "p0": round(rho00, 6),
            "p1": round(rho11, 6),
        }

    def entanglement_entropy(self, q: int) -> float:
        b = self.bloch_vector(q)
        r = min(1.0, math.sqrt(b["x"] ** 2 + b["y"] ** 2 + b["z"] ** 2))
        l1 = max(0.0, 0.5 * (1.0 + r))
        l2 = max(0.0, 0.5 * (1.0 - r))
        ent = 0.0
        for lam in (l1, l2):
            if lam > 1e-12:
                ent -= lam * math.log2(lam)
        return round(max(0.0, ent), 6)

    def fidelity_with_1q(self, q: int, alpha: complex, beta: complex) -> float:
        norm_sq = abs(alpha) ** 2 + abs(beta) ** 2
        if norm_sq <= 1e-18:
            raise SolverError("Zero target statevector")
        inv = 1.0 / math.sqrt(norm_sq)
        alpha *= inv
        beta *= inv
        bit = self._bit(q)
        st = self.state
        rho00 = 0.0
        rho11 = 0.0
        rho01 = 0j
        step = bit << 1
        for base in range(0, self.dim, step):
            for i0 in range(base, base + bit):
                a0 = st[i0]
                a1 = st[i0 | bit]
                rho00 += a0.real * a0.real + a0.imag * a0.imag
                rho11 += a1.real * a1.real + a1.imag * a1.imag
                rho01 += a0 * a1.conjugate()
        fid = (abs(alpha) ** 2) * rho00 + (abs(beta) ** 2) * rho11 + 2.0 * (alpha.conjugate() * beta * rho01).real
        return round(min(1.0, max(0.0, fid)), 8)

    def top_amplitudes(self, limit: int = 8) -> dict[str, str]:
        fmt = f"0{self.n}b"
        items = [(i, a) for i, a in enumerate(self.state) if (a.real * a.real + a.imag * a.imag) >= 1e-8]
        items.sort(key=lambda kv: -(kv[1].real ** 2 + kv[1].imag ** 2))
        out: dict[str, str] = {}
        for i, a in items[:limit]:
            out[format(i, fmt)] = f"{a.real:+.4f}{a.imag:+.4f}j"
        return out


def _parse_int(tok: str, label: str = "qubit") -> int:
    try:
        return int(tok)
    except ValueError as exc:
        raise SolverError(f"Expected integer index ({label}), got: {tok!r}") from exc


def _parse_float(tok: str, label: str = "number") -> float:
    try:
        val = float(tok)
    except ValueError as exc:
        raise SolverError(f"Expected number ({label}), got: {tok!r}") from exc
    if not math.isfinite(val):
        raise SolverError(f"Invalid number ({label}): {tok!r}")
    return val


def _expand_dsl_statements(program: str, depth: int = 0) -> list[str]:
    if depth > 2:
        raise SolverError("REPEAT nesting too deep (max 2)")
    text = (program or "").strip()
    if not text:
        return []
    out: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        while i < n and text[i] in " \t\r\n;":
            i += 1
        if i >= n:
            break
        if text[i] == "#":
            nl = text.find("\n", i)
            i = n if nl < 0 else nl + 1
            continue
        m = re.match(r"REPEAT\s+(\d+)\s*\{", text[i:], re.I)
        if m:
            count = int(m.group(1))
            if count < 1 or count > 64:
                raise SolverError("REPEAT supports between 1 and 64 repetitions")
            pos = i + m.end()
            bal = 1
            while pos < n and bal > 0:
                if text[pos] == "{":
                    bal += 1
                elif text[pos] == "}":
                    bal -= 1
                pos += 1
            if bal != 0:
                raise SolverError("Unclosed '{' in REPEAT block")
            body = text[i + m.end():pos - 1]
            sub = _expand_dsl_statements(body, depth=depth + 1)
            for _ in range(count):
                out.extend(sub)
            i = pos
            continue
        end = i
        while end < n and text[end] not in ";\n#":
            end += 1
        stmt = text[i:end].strip()
        if stmt:
            out.append(stmt)
        i = end
    return out


def render_ascii_circuit(n_qubits: int, program: str, max_cols: int = 14) -> str:
    """Renders a compact ASCII diagram of a quantum circuit."""
    stmts = _expand_dsl_statements(program)
    if not stmts or n_qubits < 1 or n_qubits > 8:
        return ""
    rows = [f"q{q}: " for q in range(n_qubits)]
    cols = 0
    for stmt in stmts:
        if cols >= max_cols:
            for q in range(n_qubits):
                rows[q] += "─…"
            break
        parts = stmt.replace(",", " ").split()
        op = parts[0].upper()
        args = parts[1:]
        cell = ["───"] * n_qubits
        try:
            if op in ("I", "X", "Y", "Z", "H", "S", "SDG", "T", "TDG", "SX", "SXDG", "RX", "RY", "RZ", "P", "U3") and args:
                q = int(args[0])
                if 0 <= q < n_qubits:
                    lbl = op[:3]
                    cell[q] = f"[{lbl}]"[:3].center(3, "─")
            elif op in ("CX", "CNOT", "CY", "CZ", "CP", "CRZ", "RXX", "RZZ") and len(args) >= 2:
                q1, q2 = int(args[0]), int(args[1])
                if 0 <= q1 < n_qubits and 0 <= q2 < n_qubits:
                    lo, hi = min(q1, q2), max(q1, q2)
                    for r in range(lo, hi + 1):
                        cell[r] = "─│─"
                    if op in ("RXX", "RZZ"):
                        cell[q1], cell[q2] = "[R]", "[R]"
                    else:
                        cell[q1] = "─●─"
                        cell[q2] = "─⊕─" if op in ("CX", "CNOT") else f"[{op[1]}]"[:3]
            elif op == "SWAP" and len(args) >= 2:
                q1, q2 = int(args[0]), int(args[1])
                if 0 <= q1 < n_qubits and 0 <= q2 < n_qubits:
                    for r in range(min(q1, q2), max(q1, q2) + 1):
                        cell[r] = "─│─"
                    cell[q1], cell[q2] = "─×─", "─×─"
            elif op in ("CCX", "TOFFOLI", "CCZ") and len(args) >= 3:
                qs = [int(args[0]), int(args[1]), int(args[2])]
                if all(0 <= q < n_qubits for q in qs):
                    for r in range(min(qs), max(qs) + 1):
                        cell[r] = "─│─"
                    cell[qs[0]], cell[qs[1]] = "─●─", "─●─"
                    cell[qs[2]] = "─⊕─" if op != "CCZ" else "─Z─"
            elif op in ("M", "MEASURE"):
                targets = [int(a) for a in args] if args else list(range(n_qubits))
                for q in targets:
                    if 0 <= q < n_qubits:
                        cell[q] = "[M]"
            elif op == "BARRIER":
                cell = ["─░─"] * n_qubits
        except ValueError:
            pass
        for q in range(n_qubits):
            rows[q] += cell[q] + "─"
        cols += 1
    return "\n".join(rows)


def render_prob_bars(probs: dict[str, float], top: int = 8) -> str:
    lines: list[str] = []
    for state, p in list(probs.items())[:top]:
        bar = "█" * max(1, int(round(p * 12)))
        lines.append(f"  |{state}> {bar:<12} {p:.4f}")
    return "\n".join(lines)


def run_dsl(reg: QuantumRegister, program: str, rng=None) -> dict:
    """Executes a text quantum circuit DSL (including REPEAT) on a QuantumRegister."""
    stmts = _expand_dsl_statements(program)
    gate_count = 0
    measured_qubits: dict[int, int] = {}
    measure_all = False

    for line in stmts:
        parts = line.replace(",", " ").split()
        op = parts[0].upper()
        args = parts[1:]

        if op == "BARRIER":
            continue
        if op in ("I", "X", "Y", "Z", "H", "S", "SDG", "T", "TDG", "SX", "SXDG"):
            if len(args) != 1:
                raise SolverError(f"Gate {op} requires 1 argument: {op} <q>")
            q = _parse_int(args[0])
            getattr(reg, op.lower())(q)
        elif op in ("RX", "RY", "RZ", "P"):
            if len(args) != 2:
                raise SolverError(f"Gate {op} requires 2 arguments: {op} <q> <angle>")
            q = _parse_int(args[0])
            ang = _parse_angle(args[1])
            getattr(reg, op.lower())(q, ang)
        elif op == "U3":
            if len(args) != 4:
                raise SolverError("Gate U3 requires 4 arguments: U3 <q> <theta> <phi> <lam>")
            reg.u3(_parse_int(args[0]), _parse_angle(args[1]), _parse_angle(args[2]), _parse_angle(args[3]))
        elif op in ("CX", "CNOT", "CY", "CZ", "SWAP"):
            if len(args) != 2:
                raise SolverError(f"Gate {op} requires 2 arguments: {op} <q1> <q2>")
            q1, q2 = _parse_int(args[0]), _parse_int(args[1])
            fn = "cx" if op in ("CX", "CNOT") else op.lower()
            getattr(reg, fn)(q1, q2)
        elif op in ("CP", "CRZ", "RXX", "RZZ"):
            if len(args) != 3:
                raise SolverError(f"Gate {op} requires 3 arguments: {op} <q1> <q2> <angle>")
            getattr(reg, op.lower())(_parse_int(args[0]), _parse_int(args[1]), _parse_angle(args[2]))
        elif op in ("CCX", "TOFFOLI", "CCZ", "CSWAP"):
            if len(args) != 3:
                raise SolverError(f"Gate {op} requires 3 arguments: {op} <q1> <q2> <q3>")
            fn = "ccx" if op in ("CCX", "TOFFOLI") else op.lower()
            getattr(reg, fn)(_parse_int(args[0]), _parse_int(args[1]), _parse_int(args[2]))
        elif op in ("M", "MEASURE"):
            if not args:
                measure_all = True
            else:
                for tok in args:
                    q = _parse_int(tok)
                    measured_qubits[q] = reg.measure_qubit(q, rng=rng)
            continue
        else:
            raise SolverError(f"Unknown quantum gate: {op}")
        gate_count += 1

    if gate_count == 0 and not measured_qubits and not measure_all:
        raise SolverError("Quantum circuit is empty")
    return {
        "gate_count": gate_count,
        "measured_qubits": measured_qubits,
        "measure_all": measure_all,
    }


# ==========================================================================
# Auxiliary math for quantum algorithms (4x4 Jacobi, QFT)
# ==========================================================================

def _exact_min_eigenvalue_symmetric(mat: list[list[float]], max_iter: int = 80) -> float:
    """Jacobi eigenvalue rotation method to find the minimum eigenvalue of a real symmetric matrix."""
    n = len(mat)
    a = [row[:] for row in mat]
    for _ in range(max_iter):
        best = 0.0
        p, q = 0, 1
        for i in range(n):
            for j in range(i + 1, n):
                val = abs(a[i][j])
                if val > best:
                    best = val
                    p, q = i, j
        if best < 1e-12:
            break
        if abs(a[p][p] - a[q][q]) < 1e-15:
            theta = math.pi / 4.0
        else:
            theta = 0.5 * math.atan2(2.0 * a[p][q], a[q][q] - a[p][p])
        c, s = math.cos(theta), math.sin(theta)
        app, aqq, apq = a[p][p], a[q][q], a[p][q]
        a[p][p] = c * c * app - 2.0 * s * c * apq + s * s * aqq
        a[q][q] = s * s * app + 2.0 * s * c * apq + c * c * aqq
        a[p][q] = a[q][p] = 0.0
        for r in range(n):
            if r != p and r != q:
                arp, arq = a[r][p], a[r][q]
                a[r][p] = a[p][r] = c * arp - s * arq
                a[r][q] = a[q][r] = s * arp + c * arq
    return min(a[i][i] for i in range(n))


def _inverse_qft(reg: QuantumRegister, qubits: list[int]) -> None:
    m = len(qubits)
    for i in range(m // 2):
        reg.swap(qubits[i], qubits[m - 1 - i])
    for i in range(m - 1, -1, -1):
        for k in range(m - 1, i, -1):
            angle = -math.pi / (1 << (k - i))
            reg.cp(qubits[k], qubits[i], angle)
        reg.h(qubits[i])


def _is_prime(n: int) -> bool:
    if n < 2:
        return False
    if n in (2, 3):
        return True
    if n % 2 == 0 or n % 3 == 0:
        return False
    d = 5
    while d * d <= n:
        if n % d == 0 or n % (d + 2) == 0:
            return False
        d += 6
    return True


# ==========================================================================
# Interactive workspace of live quantum registers
# ==========================================================================

class QuantumWorkspace:
    """In-memory store of named live registers within an Admin session."""

    def __init__(self, max_regs: int = MAX_WORKSPACES) -> None:
        self.max_regs = max_regs
        self.regs: dict[str, dict] = {}
        self.lock = threading.RLock()

    def _get(self, name: str) -> tuple[str, dict]:
        key = (name or "").strip().lower()
        if not key or key not in self.regs:
            raise SolverError(f"Register {name!r} not found. Create one: reg new <name> <qubits>")
        return key, self.regs[key]

    def handle(self, arg: str, rng_factory) -> dict:
        parts = (arg or "").strip().split(None, 2)
        if not parts:
            raise SolverError("Usage: reg <new|gate|state|measure|noise|list|reset|drop> ...")
        sub = parts[0].lower()

        with self.lock:
            if sub == "list":
                items = {
                    k: {"qubits": v["reg"].n, "gates": v["gates"]}
                    for k, v in self.regs.items()
                }
                return {
                    "ok": True,
                    "protocol": "reg",
                    "action": "list",
                    "registers": items,
                    "summary": f"Open registers ({len(items)}/{self.max_regs}): "
                               + (", ".join(f"{k}({d['qubits']}q)" for k, d in items.items()) or "none"),
                }

            if len(parts) < 2:
                raise SolverError(f"Specify a register name: reg {sub} <name> ...")
            name = parts[1].strip().lower()
            if not re.match(r"^[a-z0-9_-]{1,24}$", name):
                raise SolverError("Register name must be 1..24 chars matching [a-z0-9_-]")
            rest = parts[2].strip() if len(parts) > 2 else ""

            if sub == "new":
                if name not in self.regs and len(self.regs) >= self.max_regs:
                    raise SolverError(f"Register limit reached ({self.max_regs}); delete one via reg drop")
                n_q = _parse_int(rest, "qubits") if rest else 2
                reg = QuantumRegister(n_q)
                self.regs[name] = {"reg": reg, "gates": 0, "history": []}
                return {
                    "ok": True,
                    "protocol": "reg",
                    "action": "new",
                    "name": name,
                    "qubits": n_q,
                    "probabilities": reg.prob_map(),
                    "summary": f"Register '{name}' ({n_q}q) initialized to |{'0' * n_q}>.",
                }

            if sub == "drop":
                _, _ = self._get(name)
                del self.regs[name]
                return {
                    "ok": True,
                    "protocol": "reg",
                    "action": "drop",
                    "name": name,
                    "summary": f"Register '{name}' dropped.",
                }

            key, entry = self._get(name)
            reg: QuantumRegister = entry["reg"]

            if sub == "reset":
                reg.reset()
                entry["gates"] = 0
                entry["history"].clear()
                return {
                    "ok": True,
                    "protocol": "reg",
                    "action": "reset",
                    "name": key,
                    "qubits": reg.n,
                    "summary": f"Register '{key}' reset to |{'0' * reg.n}>.",
                }

            if sub == "gate":
                if not rest:
                    raise SolverError("Specify DSL gates, e.g.: reg gate q1 H 0; CX 0 1")
                info = run_dsl(reg, rest, rng=rng_factory(None))
                entry["gates"] += info["gate_count"]
                entry["history"].append(rest)
                probs = reg.prob_map(threshold=1e-4)
                return {
                    "ok": True,
                    "protocol": "reg",
                    "action": "gate",
                    "name": key,
                    "qubits": reg.n,
                    "gate_count": entry["gates"],
                    "measured_qubits": info["measured_qubits"],
                    "probabilities": dict(list(probs.items())[:8]),
                    "circuit": render_ascii_circuit(reg.n, "; ".join(entry["history"][-4:])),
                    "summary": f"Register '{key}': applied {info['gate_count']} ops, P={dict(list(probs.items())[:4])}",
                }

            if sub == "state":
                probs = reg.prob_map(threshold=1e-5)
                bloch = {f"q{q}": reg.bloch_vector(q) for q in range(min(4, reg.n))}
                ent = {f"q{q}": reg.entanglement_entropy(q) for q in range(min(4, reg.n))}
                amps = reg.top_amplitudes(8)
                return {
                    "ok": True,
                    "protocol": "reg",
                    "action": "state",
                    "name": key,
                    "qubits": reg.n,
                    "gates": entry["gates"],
                    "amplitudes": amps,
                    "probabilities": dict(list(probs.items())[:8]),
                    "bloch": bloch,
                    "entropies": ent,
                    "bars": render_prob_bars(probs, top=6),
                    "summary": f"State '{key}' ({reg.n}q, {entry['gates']} gates): S(q0)={ent['q0']:.3f} bits, P={dict(list(probs.items())[:4])}",
                }

            if sub == "measure":
                rng = rng_factory(None)
                if rest.lower().startswith("shots="):
                    shots = _parse_int(rest.split("=", 1)[1], "shots")
                    counts = reg.sample(shots=shots, rng=rng)
                    return {
                        "ok": True,
                        "protocol": "reg",
                        "action": "measure",
                        "name": key,
                        "counts": dict(list(counts.items())[:8]),
                        "summary": f"Sampling '{key}' ({shots} shots): {dict(list(counts.items())[:4])}",
                    }
                if rest and rest.isdigit():
                    q = _parse_int(rest, "qubit")
                    bit = reg.measure_qubit(q, rng=rng)
                    return {
                        "ok": True,
                        "protocol": "reg",
                        "action": "measure",
                        "name": key,
                        "qubit": q,
                        "outcome": bit,
                        "probabilities": dict(list(reg.prob_map(threshold=1e-4).items())[:6]),
                        "summary": f"Collapsed q{q} in register '{key}': outcome={bit}",
                    }
                counts = reg.sample(shots=1024, rng=rng)
                return {
                    "ok": True,
                    "protocol": "reg",
                    "action": "measure",
                    "name": key,
                    "counts": dict(list(counts.items())[:8]),
                    "summary": f"Measurement '{key}' (1024 shots): {dict(list(counts.items())[:4])}",
                }

            if sub == "noise":
                toks = rest.split()
                if len(toks) != 3:
                    raise SolverError("Usage: reg noise <name> <q|all> <bitflip|phaseflip|depolarize|amplitude_damp> <p>")
                target_tok, channel, p_tok = toks
                p_val = _parse_float(p_tok, "p")
                rng = rng_factory(None)
                targets = list(range(reg.n)) if target_tok.lower() == "all" else [_parse_int(target_tok, "qubit")]
                events = {f"q{q}": reg.apply_noise(q, channel, p_val, rng=rng) for q in targets}
                return {
                    "ok": True,
                    "protocol": "reg",
                    "action": "noise",
                    "name": key,
                    "channel": channel.lower(),
                    "p": p_val,
                    "events": events,
                    "probabilities": dict(list(reg.prob_map(threshold=1e-4).items())[:6]),
                    "summary": f"Noise {channel}(p={p_val}) on '{key}': {events}",
                }

            if sub == "clone":
                dst = rest.strip().lower()
                if not dst or not re.match(r"^[a-z0-9_-]{1,24}$", dst):
                    raise SolverError("Usage: reg clone <source> <new_name>")
                if dst not in self.regs and len(self.regs) >= self.max_regs:
                    raise SolverError(f"Register limit reached ({self.max_regs})")
                new_reg = QuantumRegister(reg.n)
                new_reg.state = reg.state[:]
                self.regs[dst] = {"reg": new_reg, "gates": entry["gates"], "history": list(entry["history"])}
                return {
                    "ok": True,
                    "protocol": "reg",
                    "action": "clone",
                    "source": key,
                    "target": dst,
                    "qubits": reg.n,
                    "summary": f"Register '{key}' cloned to '{dst}' ({reg.n}q).",
                }

            if sub == "density":
                q = _parse_int(rest, "qubit") if rest else 0
                b = reg.bloch_vector(q)
                rho00 = round(b["p0"], 6)
                rho11 = round(b["p1"], 6)
                rho01 = complex(0.5 * b["x"], -0.5 * b["y"])
                rho10 = rho01.conjugate()
                ent = reg.entanglement_entropy(q)
                return {
                    "ok": True,
                    "protocol": "reg",
                    "action": "density",
                    "name": key,
                    "qubit": q,
                    "rho": {
                        "00": rho00,
                        "01": f"{rho01.real:+.5f}{rho01.imag:+.5f}j",
                        "10": f"{rho10.real:+.5f}{rho10.imag:+.5f}j",
                        "11": rho11,
                    },
                    "purity": b["purity"],
                    "entropy": ent,
                    "summary": f"Density matrix ρ(q{q}) in '{key}': diag=({rho00}, {rho11}), purity={b['purity']}, S={ent:.3f}",
                }

            if sub == "fidelity":
                if not rest:
                    raise SolverError("Usage: reg fidelity <reg1> <reg2>")
                key2, entry2 = self._get(rest)
                reg2: QuantumRegister = entry2["reg"]
                if reg.n != reg2.n:
                    raise SolverError(f"Registers must have the same qubit count ({reg.n} != {reg2.n})")
                overlap = sum(a.conjugate() * b for a, b in zip(reg.state, reg2.state))
                fid = round(min(1.0, max(0.0, abs(overlap) ** 2)), 8)
                return {
                    "ok": True,
                    "protocol": "reg",
                    "action": "fidelity",
                    "reg1": key,
                    "reg2": key2,
                    "fidelity": fid,
                    "summary": f"Overlap F(|{key}>, |{key2}>) = {fid:.6f}",
                }

            raise SolverError(f"Unknown reg subcommand: {sub}")


# ==========================================================================
# AbsoluteSolverQuantum protocol engine
# ==========================================================================

class AbsoluteSolverQuantum:
    """Executes quantum protocols and Copper-9 world operations. Restricted to OS Administrators."""

    def __init__(self) -> None:
        require_admin_access("init")
        self.max_n = max_qubits()
        self.workspace = QuantumWorkspace()
        self._world = None

    def world_engine(self):
        if self._world is None:
            from j_solver_world import SolverWorld
            self._world = SolverWorld(self)
        return self._world

    def _rng(self, seed: int | None):
        return random.Random(seed) if seed is not None else secrets.SystemRandom()

    def bell(self, variant: str = "phi+", shots: int = 1024, seed: int | None = None) -> dict:
        v = (variant or "phi+").strip().lower()
        if v not in ("phi+", "phi-", "psi+", "psi-"):
            raise SolverError("Valid Bell states: phi+, phi-, psi+, psi-")
        reg = QuantumRegister(2)
        if v in ("phi-", "psi-"):
            reg.x(0)
        if v in ("psi+", "psi-"):
            reg.x(1)
        reg.h(0).cx(0, 1)
        entropy = reg.entanglement_entropy(0)
        bloch0 = reg.bloch_vector(0)
        counts = reg.sample(shots=shots, rng=self._rng(seed))
        probs = reg.prob_map()
        return {
            "ok": True,
            "protocol": "bell",
            "variant": v,
            "qubits": 2,
            "entanglement_entropy": entropy,
            "bloch_q0": bloch0,
            "probabilities": probs,
            "counts": counts,
            "summary": f"Bell state |{v}>: S(q0)={entropy:.3f} bits, P={probs}",
        }

    def ghz(self, n: int = 3, shots: int = 1024, seed: int | None = None) -> dict:
        if n < 2 or n > self.max_n:
            raise SolverError(f"GHZ requires between 2 and {self.max_n} qubits")
        reg = QuantumRegister(n)
        reg.h(0)
        for q in range(1, n):
            reg.cx(0, q)
        entropy = reg.entanglement_entropy(0)
        probs = reg.prob_map()
        counts = reg.sample(shots=shots, rng=self._rng(seed))
        return {
            "ok": True,
            "protocol": "ghz",
            "qubits": n,
            "entanglement_entropy": entropy,
            "probabilities": probs,
            "counts": counts,
            "summary": f"GHZ({n}): S(q0)={entropy:.3f} bits, P={probs}",
        }

    def teleport(self, theta: float = 1.1, phi: float = 0.7, seed: int | None = None) -> dict:
        rng = self._rng(seed)
        alpha = complex(math.cos(theta / 2.0))
        beta = cmath.exp(1j * phi) * math.sin(theta / 2.0)

        reg = QuantumRegister(3)
        reg.ry(0, theta).rz(0, phi)
        reg.h(1).cx(1, 2)
        reg.cx(0, 1).h(0)
        m0 = reg.measure_qubit(0, rng=rng)
        m1 = reg.measure_qubit(1, rng=rng)
        if m1 == 1:
            reg.x(2)
        if m0 == 1:
            reg.z(2)
        fid = reg.fidelity_with_1q(2, alpha, beta)
        bloch2 = reg.bloch_vector(2)
        return {
            "ok": True,
            "protocol": "teleport",
            "theta": round(theta, 6),
            "phi": round(phi, 6),
            "classical_bits": [m0, m1],
            "fidelity": fid,
            "bloch_q2": bloch2,
            "summary": f"Quantum teleportation |psi(θ={theta:.2f}, φ={phi:.2f})>: bits=({m0},{m1}), fidelity={fid:.6f}",
        }

    def deutsch_jozsa(self, oracle: str = "balanced", n: int = 3, seed: int | None = None) -> dict:
        if n < 1 or n + 1 > self.max_n:
            raise SolverError(f"Deutsch-Jozsa n must be between 1 and {self.max_n - 1}")
        kind = (oracle or "balanced").strip().lower()
        if kind not in ("constant0", "constant1", "balanced"):
            raise SolverError("Oracle must be constant0, constant1, or balanced")

        reg = QuantumRegister(n + 1)
        anc = n
        reg.x(anc)
        for q in range(n + 1):
            reg.h(q)
        if kind == "constant1":
            reg.x(anc)
        elif kind == "balanced":
            for q in range(n):
                reg.cx(q, anc)
        for q in range(n):
            reg.h(q)

        probs = reg.probabilities()
        p_all_zero = round(sum(p for idx, p in enumerate(probs) if (idx >> 1) == 0), 8)
        verdict = "constant" if p_all_zero > 0.5 else "balanced"
        rng = self._rng(seed)
        measured = "".join(str(reg.measure_qubit(q, rng=rng)) for q in range(n))
        return {
            "ok": True,
            "protocol": "deutsch_jozsa",
            "oracle": kind,
            "n": n,
            "p_zero_input": p_all_zero,
            "measured_input": measured,
            "verdict": verdict,
            "summary": f"Deutsch-Jozsa (n={n}, oracle={kind}): P(0..0)={p_all_zero:.6f} -> verdict: {verdict}",
        }

    def bernstein_vazirani(self, secret: str = "10110", seed: int | None = None) -> dict:
        bits = (secret or "").strip()
        if not bits or any(c not in "01" for c in bits):
            raise SolverError("Bernstein-Vazirani secret must be a binary string, e.g. 10110")
        n = len(bits)
        if n + 1 > self.max_n:
            raise SolverError(f"Bernstein-Vazirani secret length must be between 1 and {self.max_n - 1}")
        reg = QuantumRegister(n + 1)
        reg.x(n)
        for q in range(n + 1):
            reg.h(q)
        for q, ch in enumerate(bits):
            if ch == "1":
                reg.cx(q, n)
        for q in range(n):
            reg.h(q)
        probs = reg.probabilities()
        target_idx = int(bits, 2)
        success_prob = round(probs[target_idx << 1] + probs[(target_idx << 1) | 1], 8)
        rng = self._rng(seed)
        recovered = "".join(str(reg.measure_qubit(q, rng=rng)) for q in range(n))
        return {
            "ok": True,
            "protocol": "bv",
            "secret": bits,
            "recovered": recovered,
            "queries": 1,
            "success_prob": success_prob,
            "summary": f"Bernstein-Vazirani (1 query): secret={bits}, recovered={recovered}, P={success_prob:.6f}",
        }

    def _grover_core(self, n: int, marked: set[int], shots: int, seed: int | None) -> dict:
        dim = 1 << n
        m = len(marked)
        reg = QuantumRegister(n)
        for q in range(n):
            reg.h(q)

        if m == 0 or m == dim:
            iterations = 0
        else:
            iterations = max(1, int(math.floor((math.pi / 4.0) * math.sqrt(dim / m))))

        st = reg.state
        for _ in range(iterations):
            for idx in marked:
                st[idx] = -st[idx]
            mean = sum(st) / dim
            two_mean = 2.0 * mean
            for idx in range(dim):
                st[idx] = two_mean - st[idx]

        probs = reg.probabilities()
        fmt = f"0{n}b"
        marked_prob = round(sum(probs[idx] for idx in marked), 8)
        best_idx = max(range(dim), key=lambda i: probs[i])
        counts = reg.sample(shots=shots, rng=self._rng(seed))
        return {
            "qubits": n,
            "iterations": iterations,
            "marked_prob": marked_prob,
            "top_state": format(best_idx, fmt),
            "top_prob": round(probs[best_idx], 8),
            "counts": counts,
            "prob_map": reg.prob_map(threshold=1e-4),
        }

    def grover(self, target: str = "1011", shots: int = 1024, seed: int | None = None) -> dict:
        bits = (target or "").strip()
        if not bits or any(c not in "01" for c in bits):
            raise SolverError("Grover target must be a binary string, e.g. 1011")
        n = len(bits)
        if n < 2 or n > self.max_n:
            raise SolverError(f"Grover target length must be between 2 and {self.max_n} bits")
        target_idx = int(bits, 2)
        core = self._grover_core(n, {target_idx}, shots=shots, seed=seed)
        return {
            "ok": True,
            "protocol": "grover",
            "target": bits,
            "qubits": n,
            "iterations": core["iterations"],
            "target_prob": core["marked_prob"],
            "top_state": core["top_state"],
            "top_prob": core["top_prob"],
            "counts": core["counts"],
            "summary": (
                f"Grover |{bits}> ({n}q, {core['iterations']} iters): "
                f"P(target)={core['marked_prob']:.4f}, top={core['top_state']}"
            ),
        }

    def qft(self, input_bits: str = "101") -> dict:
        bits = (input_bits or "").strip()
        if not bits or any(c not in "01" for c in bits):
            raise SolverError("QFT input must be a binary string, e.g. 101")
        n = len(bits)
        if n < 1 or n > self.max_n:
            raise SolverError(f"QFT qubit count must be between 1 and {self.max_n}")

        reg = QuantumRegister(n)
        for q, ch in enumerate(bits):
            if ch == "1":
                reg.x(q)

        for q in range(n):
            reg.h(q)
            for k in range(q + 1, n):
                reg.cp(k, q, math.pi / (1 << (k - q)))
        for q in range(n // 2):
            reg.swap(q, n - 1 - q)

        probs = reg.probabilities()
        expected_uniform = 1.0 / (1 << n)
        max_dev = max(abs(p - expected_uniform) for p in probs)
        phases = [round(cmath.phase(reg.state[i]), 5) for i in range(min(8, reg.dim))]

        _inverse_qft(reg, list(range(n)))
        orig_idx = int(bits, 2)
        roundtrip_fid = round(abs(reg.state[orig_idx]) ** 2, 8)
        return {
            "ok": True,
            "protocol": "qft",
            "input": bits,
            "qubits": n,
            "uniform_prob": round(expected_uniform, 8),
            "max_prob_deviation": round(max_dev, 10),
            "sample_phases_rad": phases,
            "roundtrip_fidelity": roundtrip_fid,
            "summary": (
                f"QFT |{bits}> ({n}q): uniform P={expected_uniform:.4f} "
                f"(dev {max_dev:.2e}), roundtrip={roundtrip_fid:.6f}"
            ),
        }

    def qpe(self, phase_turns: float = 0.375, precision: int = 5, seed: int | None = None) -> dict:
        max_prec = min(8, self.max_n - 1)
        if precision < 3 or precision > max_prec:
            raise SolverError(f"QPE precision must be between 3 and {max_prec} bits")
        phi = phase_turns % 1.0
        reg = QuantumRegister(precision + 1)
        eig = precision
        reg.x(eig)
        for q in range(precision):
            reg.h(q)
            power = 1 << (precision - 1 - q)
            reg.cp(q, eig, 2.0 * math.pi * phi * power)
        _inverse_qft(reg, list(range(precision)))

        probs = reg.probabilities()
        count_probs: dict[str, float] = {}
        fmt = f"0{precision}b"
        for idx, p in enumerate(probs):
            k = idx >> 1
            lbl = format(k, fmt)
            count_probs[lbl] = count_probs.get(lbl, 0.0) + p
        best_bits, best_prob = max(count_probs.items(), key=lambda kv: kv[1])
        est_phase = int(best_bits, 2) / float(1 << precision)
        err = min(abs(est_phase - phi), 1.0 - abs(est_phase - phi))
        counts = reg.sample(shots=512, rng=self._rng(seed))
        return {
            "ok": True,
            "protocol": "qpe",
            "true_phase": round(phi, 6),
            "estimated_phase": round(est_phase, 6),
            "error": round(err, 6),
            "precision_bits": precision,
            "top_bits": best_bits,
            "top_prob": round(best_prob, 6),
            "counts": dict(list(counts.items())[:6]),
            "summary": (
                f"QPE ({precision} bits): true_phase={phi:.5f}, estimated={est_phase:.5f} "
                f"(|{best_bits}>, P={best_prob:.4f}, error={err:.5f})"
            ),
        }

    def shor(self, n_val: int = 15, seed: int | None = None) -> dict:
        if n_val < 4:
            raise SolverError("Shor's algorithm requires N >= 4")
        if n_val % 2 == 0:
            return {
                "ok": True,
                "protocol": "shor",
                "N": n_val,
                "method": "classical_parity",
                "factors": [2, n_val // 2],
                "summary": f"Shor N={n_val}: even number, trivial factors = 2 × {n_val // 2}",
            }
        if _is_prime(n_val):
            return {
                "ok": True,
                "protocol": "shor",
                "N": n_val,
                "method": "primality_check",
                "factors": [n_val],
                "summary": f"Shor N={n_val}: prime number, no non-trivial factors.",
            }

        n_work = n_val.bit_length()
        t = max(4, n_work + 1)
        if n_val == 15:
            t = 4
        if t + n_work > self.max_n:
            raise SolverError(
                f"Quantum factorization of N={n_val} requires {t + n_work}q (current limit J_SOLVER_MAX_QUBITS={self.max_n})"
            )

        rng = self._rng(seed)
        candidates = [a for a in range(2, min(n_val, 24)) if math.gcd(a, n_val) == 1]
        # Skip trivial non-coprime classical gcd shortcuts so the quantum period-finding circuit runs
        for g_cand in range(2, min(n_val, 24)):
            g = math.gcd(g_cand, n_val)
            if 1 < g < n_val:
                pass  # keep quantum path for coprime bases

        dim_x = 1 << t
        dim_y = 1 << n_work
        for a in candidates[:6]:
            reg = QuantumRegister(t + n_work)
            # |0>_x |1>_y
            reg.state[0] = 0j
            reg.state[1] = 1.0 + 0j  # x=0, y=1
            for q in range(t):
                reg.h(q)

            # Unitary modular exponentiation: U |x>|y> = |x>|(y * a^x) mod N>
            new_st = [0j] * reg.dim
            a_pows = [pow(a, x, n_val) for x in range(dim_x)]
            for x in range(dim_x):
                base = x << n_work
                ax = a_pows[x]
                for y in range(dim_y):
                    y_new = (y * ax) % n_val if y < n_val else y
                    new_st[base | y_new] += reg.state[base | y]
            reg.state = new_st

            _inverse_qft(reg, list(range(t)))
            samples = reg.sample(shots=16, rng=rng)

            for bitstr in samples:
                x_meas = int(bitstr[:t], 2)
                if x_meas == 0:
                    continue
                frac = Fraction(x_meas, dim_x).limit_denominator(n_val)
                r = frac.denominator
                if r % 2 == 1:
                    if 2 * r < n_val:
                        r *= 2
                    else:
                        continue
                if pow(a, r, n_val) != 1:
                    continue
                half = pow(a, r // 2, n_val)
                if half == n_val - 1 or half == 1:
                    continue
                f1 = math.gcd(half - 1, n_val)
                f2 = math.gcd(half + 1, n_val)
                factors = sorted([f for f in (f1, f2) if 1 < f < n_val])
                if len(factors) == 2 and factors[0] * factors[1] == n_val:
                    return {
                        "ok": True,
                        "protocol": "shor",
                        "N": n_val,
                        "a": a,
                        "period_r": r,
                        "qubits": t + n_work,
                        "factors": factors,
                        "method": "quantum_period_finding",
                        "summary": f"Shor N={n_val} ({t + n_work}q, a={a}, period r={r}): factors = {factors[0]} × {factors[1]}",
                    }

        raise SolverError(f"Failed to find period for N={n_val} across quantum measurement shots")

    def vqe(self, hx: float = 0.5, hz: float = 0.3, jzz: float = 1.0) -> dict:
        # 4x4 Hamiltonian matrix H = hx*(X0+X1) + hz*(Z0+Z1) + jzz*(Z0*Z1)
        hmat = [[0.0] * 4 for _ in range(4)]
        z_diag = [(1, 1), (1, -1), (-1, 1), (-1, -1)]
        for i, (z0, z1) in enumerate(z_diag):
            hmat[i][i] = hz * (z0 + z1) + jzz * (z0 * z1)
        # X0: 0<->2, 1<->3; X1: 0<->1, 2<->3 (symmetric matrix H)
        for u, v in ((0, 2), (1, 3), (0, 1), (2, 3)):
            hmat[u][v] += hx
            hmat[v][u] += hx
        exact_energy = _exact_min_eigenvalue_symmetric(hmat)

        def eval_energy(params: list[float]) -> float:
            reg = QuantumRegister(2)
            reg.ry(0, params[0]).ry(1, params[1]).cx(0, 1).ry(0, params[2]).ry(1, params[3])
            return (
                hx * (reg.expect_x(0) + reg.expect_x(1))
                + hz * (reg.expect_z(0) + reg.expect_z(1))
                + jzz * reg.expect_zz(0, 1)
            )

        starts = [
            [0.2, -0.3, 0.4, -0.2],
            [math.pi / 2.0, math.pi, 0.0, 0.0],
            [0.0, math.pi, math.pi / 2.0, 0.0],
            [math.pi / 2.0, 0.0, 0.0, math.pi],
        ]
        best_e = float("inf")
        best_p = starts[0][:]
        for seed_p in starts:
            cur_p = seed_p[:]
            cur_e = eval_energy(cur_p)
            for step in (0.6, 0.25, 0.08, 0.02, 0.004):
                improved = True
                while improved:
                    improved = False
                    for idx in range(4):
                        for delta in (step, -step):
                            cand = cur_p[:]
                            cand[idx] += delta
                            ce = eval_energy(cand)
                            if ce < cur_e - 1e-9:
                                cur_e, cur_p = ce, cand
                                improved = True
            if cur_e < best_e:
                best_e, best_p = cur_e, cur_p

        reg_final = QuantumRegister(2)
        reg_final.ry(0, best_p[0]).ry(1, best_p[1]).cx(0, 1).ry(0, best_p[2]).ry(1, best_p[3])
        err = abs(best_e - exact_energy)
        return {
            "ok": True,
            "protocol": "vqe",
            "hx": hx,
            "hz": hz,
            "jzz": jzz,
            "vqe_energy": round(best_e, 6),
            "exact_energy": round(exact_energy, 6),
            "error": round(err, 6),
            "optimal_params": [round(x, 4) for x in best_p],
            "probabilities": reg_final.prob_map(threshold=1e-4),
            "summary": f"VQE (2q Ising): E_vqe={best_e:.5f}, E_exact={exact_energy:.5f} (Δ={err:.5f})",
        }

    def qaoa(self, edges_str: str = "0-1,1-2,2-3,3-0", shots: int = 512, seed: int | None = None) -> dict:
        raw_edges = [e.strip() for e in (edges_str or "").split(",") if e.strip()]
        if not raw_edges:
            raise SolverError("Specify graph edges, e.g.: qaoa 0-1,1-2,2-3,3-0")
        edges: list[tuple[int, int]] = []
        max_node = 0
        for item in raw_edges:
            m = re.match(r"^(\d+)\s*[-:]\s*(\d+)$", item)
            if not m:
                raise SolverError(f"Invalid edge {item!r}; expected u-v")
            u, v = int(m.group(1)), int(m.group(2))
            if u == v:
                raise SolverError("Self-loops u-u are not allowed in MaxCut")
            edges.append((u, v))
            max_node = max(max_node, u, v)
        n = max_node + 1
        limit = min(8, self.max_n)
        if n < 2 or n > limit:
            raise SolverError(f"QAOA vertex count must be between 2 and {limit}")

        # Exact classical maximum for comparison
        opt_cut = 0
        for idx in range(1 << n):
            cut = sum(1 for u, v in edges if ((idx >> (n - 1 - u)) & 1) != ((idx >> (n - 1 - v)) & 1))
            if cut > opt_cut:
                opt_cut = cut

        def run_ansatz(gamma: float, beta: float) -> tuple[float, QuantumRegister]:
            reg = QuantumRegister(n)
            for q in range(n):
                reg.h(q)
            for u, v in edges:
                reg.rzz(u, v, gamma)
            for q in range(n):
                reg.rx(q, 2.0 * beta)
            exp_cut = sum(0.5 * (1.0 - reg.expect_zz(u, v)) for u, v in edges)
            return exp_cut, reg

        best_val = -1.0
        best_gb = (0.5, 0.4)
        for ig in range(1, 10):
            g = ig * math.pi / 10.0
            for ib in range(1, 8):
                b = ib * math.pi / 16.0
                val, _ = run_ansatz(g, b)
                if val > best_val:
                    best_val, best_gb = val, (g, b)

        g0, b0 = best_gb
        for step in (0.15, 0.05):
            for dg in (-step, 0.0, step):
                for db in (-step, 0.0, step):
                    val, _ = run_ansatz(g0 + dg, b0 + db)
                    if val > best_val:
                        best_val, best_gb = val, (g0 + dg, b0 + db)
            g0, b0 = best_gb

        exp_cut, final_reg = run_ansatz(*best_gb)
        counts = final_reg.sample(shots=shots, rng=self._rng(seed))
        fmt = f"0{n}b"
        best_bits = max(
            counts,
            key=lambda bs: (
                sum(1 for u, v in edges if bs[u] != bs[v]),
                counts[bs],
            ),
        )
        best_cut_val = sum(1 for u, v in edges if best_bits[u] != best_bits[v])
        ratio = round(best_cut_val / opt_cut, 4) if opt_cut > 0 else 1.0
        return {
            "ok": True,
            "protocol": "qaoa",
            "qubits": n,
            "edges": [f"{u}-{v}" for u, v in edges],
            "gamma": round(best_gb[0], 4),
            "beta": round(best_gb[1], 4),
            "expected_cut": round(exp_cut, 4),
            "best_cut_bits": best_bits,
            "best_cut_value": best_cut_val,
            "optimal_cut": opt_cut,
            "approx_ratio": ratio,
            "counts": dict(list(counts.items())[:6]),
            "summary": (
                f"QAOA MaxCut ({n} vertices, {len(edges)} edges): cut |{best_bits}> = "
                f"{best_cut_val}/{opt_cut} (ratio={ratio}, <C>={exp_cut:.2f})"
            ),
        }

    def bb84(self, length: int = 16, eve: bool = False, seed: int | None = None) -> dict:
        if length < 8 or length > 128:
            raise SolverError("BB84 photon sequence length must be between 8 and 128")
        rng = self._rng(seed)
        alice_bits = [rng.randint(0, 1) for _ in range(length)]
        alice_bases = [rng.choice(("Z", "X")) for _ in range(length)]
        bob_bases = [rng.choice(("Z", "X")) for _ in range(length)]

        bob_bits: list[int] = []
        eve_intercepts = 0
        for i in range(length):
            photon = QuantumRegister(1)
            if alice_bits[i] == 1:
                photon.x(0)
            if alice_bases[i] == "X":
                photon.h(0)
            if eve:
                eve_intercepts += 1
                eb = rng.choice(("Z", "X"))
                if eb == "X":
                    photon.h(0)
                _ = photon.measure_qubit(0, rng=rng)
                if eb == "X":
                    photon.h(0)
            if bob_bases[i] == "X":
                photon.h(0)
            bob_bits.append(photon.measure_qubit(0, rng=rng))

        sifted_alice = [alice_bits[i] for i in range(length) if alice_bases[i] == bob_bases[i]]
        sifted_bob = [bob_bits[i] for i in range(length) if alice_bases[i] == bob_bases[i]]
        mismatches = sum(1 for a, b in zip(sifted_alice, sifted_bob) if a != b)
        qber = round(mismatches / len(sifted_alice), 4) if sifted_alice else 0.0
        detected = qber > 0.11
        sifted_key = "".join(str(b) for b in sifted_bob)
        return {
            "ok": True,
            "protocol": "bb84",
            "photons": length,
            "eve_active": eve,
            "eve_intercepts": eve_intercepts,
            "sifted_length": len(sifted_alice),
            "mismatches": mismatches,
            "qber": qber,
            "eavesdropper_detected": detected,
            "sifted_key": sifted_key,
            "summary": (
                f"BB84 ({length} photons, Eve={'YES' if eve else 'NO'}): key={len(sifted_alice)} bits ({sifted_key}), "
                f"QBER={qber:.1%}, eavesdropper={'DETECTED' if detected else 'not detected'}"
            ),
        }

    def superdense(self, bits: str = "10", seed: int | None = None) -> dict:
        b = (bits or "10").strip()
        if b not in ("00", "01", "10", "11"):
            raise SolverError("Superdense coding accepts 2 bits: 00, 01, 10, or 11")
        reg = QuantumRegister(2)
        reg.h(0).cx(0, 1)
        if b[0] == "1":
            reg.z(0)
        if b[1] == "1":
            reg.x(0)
        # Receiver-side decoding
        reg.cx(0, 1).h(0)
        target_idx = int(b, 2)
        fid = round(abs(reg.state[target_idx]) ** 2, 8)
        rng = self._rng(seed)
        decoded = f"{reg.measure_qubit(0, rng=rng)}{reg.measure_qubit(1, rng=rng)}"
        return {
            "ok": True,
            "protocol": "superdense",
            "input": b,
            "decoded": decoded,
            "fidelity": fid,
            "summary": f"Superdense coding |{b}> over 1 qubit: decoded={decoded}, fidelity={fid:.6f}",
        }

    def qec(self, mode: str = "bit", error_qubit: int = 1, seed: int | None = None) -> dict:
        m = (mode or "bit").strip().lower()
        if m not in ("bit", "phase"):
            raise SolverError("QEC mode must be bit or phase")
        if error_qubit not in (0, 1, 2):
            raise SolverError("QEC error qubit index must be 0, 1, or 2")
        if self.max_n < 5:
            raise SolverError("QEC requires at least 5 qubits")

        theta, phi = 1.1, 0.7
        alpha = complex(math.cos(theta / 2.0))
        beta = cmath.exp(1j * phi) * math.sin(theta / 2.0)

        reg = QuantumRegister(5)
        reg.ry(0, theta).rz(0, phi)
        # 3-qubit repetition encoding (+ Hadamard basis for phase-flip)
        reg.cx(0, 1).cx(0, 2)
        if m == "phase":
            reg.h(0).h(1).h(2)

        # Error injection
        if m == "bit":
            reg.x(error_qubit)
        else:
            reg.z(error_qubit)

        # Syndrome extraction and correction
        if m == "phase":
            reg.h(0).h(1).h(2)
        reg.cx(0, 3).cx(1, 3)
        reg.cx(1, 4).cx(2, 4)
        rng = self._rng(seed)
        s0 = reg.measure_qubit(3, rng=rng)
        s1 = reg.measure_qubit(4, rng=rng)
        syndrome = (s0, s1)
        fix_map = {(1, 0): 0, (1, 1): 1, (0, 1): 2}
        fixed_q = fix_map.get(syndrome)
        if fixed_q is not None:
            reg.x(fixed_q)
        reg.cx(0, 2).cx(0, 1)

        fid = reg.fidelity_with_1q(0, alpha, beta)
        return {
            "ok": True,
            "protocol": "qec",
            "mode": m,
            "injected_error_qubit": error_qubit,
            "syndrome": list(syndrome),
            "corrected_qubit": fixed_q,
            "fidelity": fid,
            "summary": (
                f"QEC ({m}-flip on q{error_qubit}): syndrome=({s0},{s1}) -> "
                f"corrected q{fixed_q}, fidelity={fid:.6f}"
            ),
        }

    def quantum_walk(self, steps: int = 4, seed: int | None = None) -> dict:
        if steps < 0 or steps > 32:
            raise SolverError("Quantum walk steps must be between 0 and 32")
        if self.max_n < 4:
            raise SolverError("8-node quantum walk requires at least 4 qubits")
        reg = QuantumRegister(4)  # q0: coin, q1..q3: position 0..7
        # Symmetric initial coin state (|0> + i|1>)/sqrt(2)
        reg.h(0).s(0)
        for _ in range(steps):
            reg.h(0)
            new_st = [0j] * 16
            for idx, amp in enumerate(reg.state):
                if amp == 0j:
                    continue
                coin = (idx >> 3) & 1
                pos = idx & 7
                next_pos = (pos + 1) & 7 if coin == 1 else (pos - 1) & 7
                new_st[(coin << 3) | next_pos] += amp
            reg.state = new_st

        pos_probs: dict[str, float] = {}
        probs = reg.probabilities()
        for pos in range(8):
            p = probs[pos] + probs[8 | pos]
            if p >= 1e-6:
                pos_probs[str(pos)] = round(p, 6)
        counts = reg.sample(shots=512, rng=self._rng(seed))
        return {
            "ok": True,
            "protocol": "qwalk",
            "steps": steps,
            "positions": pos_probs,
            "counts": dict(list(counts.items())[:6]),
            "summary": f"Hadamard quantum walk ({steps} steps on 8-cycle): P(pos)={pos_probs}",
        }

    def qrng(self, bits: int = 16, seed: int | None = None) -> dict:
        if bits < 1 or bits > 256:
            raise SolverError("QRNG supports between 1 and 256 bits per call")
        rng = self._rng(seed)
        chunk = min(8, self.max_n)
        out_bits: list[str] = []
        remaining = bits
        while remaining > 0:
            k = min(chunk, remaining)
            reg = QuantumRegister(k)
            for q in range(k):
                reg.h(q)
            sample_str = next(iter(reg.sample(shots=1, rng=rng)))
            out_bits.append(sample_str)
            remaining -= k
        bitstring = "".join(out_bits)
        val = int(bitstring, 2)
        hex_len = max(1, (bits + 3) // 4)
        hex_str = f"0x{val:0{hex_len}x}"
        return {
            "ok": True,
            "protocol": "qrng",
            "num_bits": bits,
            "bits": bitstring,
            "hex": hex_str,
            "int": val,
            "summary": f"QRNG ({bits} bits): {bitstring} ({hex_str}, int={val})",
        }

    def solve_boolean(self, expr: str, shots: int = 1024, seed: int | None = None) -> dict:
        var_names, fn = _compile_boolean_oracle(expr, self.max_n)
        n = len(var_names)
        dim = 1 << n
        marked: set[int] = set()
        solutions: list[dict[str, int]] = []
        solution_bits: list[str] = []
        fmt = f"0{n}b"
        for idx in range(dim):
            bits = format(idx, fmt)
            env = {name: int(bits[i]) for i, name in enumerate(var_names)}
            if fn(env):
                marked.add(idx)
                solution_bits.append(bits)
                solutions.append(env)

        if not marked:
            return {
                "ok": True,
                "protocol": "solve",
                "expression": expr,
                "variables": var_names,
                "status": "unsatisfiable",
                "solutions": [],
                "solution_bits": [],
                "iterations": 0,
                "solution_prob": 0.0,
                "counts": {},
                "summary": f"Quantum SAT ({expr}): no solutions (unsatisfiable).",
            }

        core = self._grover_core(n, marked, shots=shots, seed=seed)
        status = "tautology" if len(marked) == dim else "satisfiable"
        return {
            "ok": True,
            "protocol": "solve",
            "expression": expr,
            "variables": var_names,
            "status": status,
            "solutions": solutions[:16],
            "solution_bits": solution_bits[:16],
            "total_solutions": len(marked),
            "iterations": core["iterations"],
            "solution_prob": core["marked_prob"],
            "counts": core["counts"],
            "summary": (
                f"Quantum SAT ({expr}): status={status}, solutions={len(marked)}/{dim}, "
                f"iters={core['iterations']}, P(sol)={core['marked_prob']:.4f}, "
                f"sample={solutions[0]}"
            ),
        }

    def run_circuit(self, n_qubits: int, program: str, shots: int = 1024, seed: int | None = None) -> dict:
        reg = QuantumRegister(n_qubits)
        rng = self._rng(seed)
        info = run_dsl(reg, program, rng=rng)
        top_probs = dict(list(reg.prob_map(threshold=1e-5).items())[:8])
        bloch = {f"q{q}": reg.bloch_vector(q) for q in range(min(4, n_qubits))}
        counts = reg.sample(shots=shots, rng=rng)
        return {
            "ok": True,
            "protocol": "run",
            "qubits": n_qubits,
            "gate_count": info["gate_count"],
            "measured_qubits": info["measured_qubits"],
            "top_probs": top_probs,
            "bloch": bloch,
            "counts": dict(list(counts.items())[:8]),
            "circuit": render_ascii_circuit(n_qubits, program),
            "summary": f"Circuit ({n_qubits}q, {info['gate_count']} gates): P={top_probs}",
        }

    def benchmark(self, max_n: int = 10) -> dict:
        cap = max(2, min(int(max_n), self.max_n))
        rows: list[dict] = []
        for n in range(2, cap + 1):
            t0 = time.perf_counter()
            reg = QuantumRegister(n)
            for q in range(n):
                reg.h(q)
            for q in range(n - 1):
                reg.cx(q, q + 1)
            _ = reg.probabilities()
            dt_ms = round((time.perf_counter() - t0) * 1000.0, 3)
            rows.append({"qubits": n, "amplitudes": 1 << n, "ms": dt_ms})
        return {
            "ok": True,
            "protocol": "bench",
            "max_qubits": cap,
            "rows": rows,
            "summary": f"Benchmark 2..{cap}q: {rows[-1]['qubits']}q ({rows[-1]['amplitudes']} amps) in {rows[-1]['ms']} ms",
        }

    # --- 12 extended quantum algorithms and protocols ---

    def w_state(self, n: int = 3, shots: int = 512, seed: int | None = None) -> dict:
        if n < 2 or n > self.max_n:
            raise SolverError(f"W-state requires between 2 and {self.max_n} qubits")
        reg = QuantumRegister(n)
        # Sequential preparation of |W_n> = 1/sqrt(n) * sum |e_k>
        reg.x(0)
        for q in range(n - 1):
            theta = 2.0 * math.acos(math.sqrt(1.0 / (n - q)))
            # Controlled RY(theta) with control q and target q+1:
            reg.ry(q + 1, theta / 2.0)
            reg.cx(q, q + 1)
            reg.ry(q + 1, -theta / 2.0)
            reg.cx(q, q + 1)
            # Transfer excitation to the appropriate branch via cx(q+1, q)
            reg.cx(q + 1, q)
        probs = reg.prob_map(threshold=1e-5)
        ent = reg.entanglement_entropy(0)
        counts = reg.sample(shots=shots, rng=self._rng(seed))
        return {
            "ok": True,
            "protocol": "wstate",
            "qubits": n,
            "entanglement_entropy_q0": ent,
            "probabilities": probs,
            "counts": counts,
            "summary": f"W({n}) state: S(q0)={ent:.3f} bits, P={probs}",
        }

    def chsh(self, shots: int = 1024, seed: int | None = None) -> dict:
        rng = self._rng(seed)
        # Measurement angle settings (theta_A, theta_B) for maximal 2*sqrt(2) violation on |Phi+>
        settings = [
            ("AB", 0.0, math.pi / 4.0, +1),
            ("AB'", 0.0, -math.pi / 4.0, +1),
            ("A'B", math.pi / 2.0, math.pi / 4.0, +1),
            ("A'B'", math.pi / 2.0, -math.pi / 4.0, -1),
        ]
        corrs: dict[str, float] = {}
        exact_s = 0.0
        meas_s = 0.0
        per_setting = max(64, shots // 4)
        for label, a_ang, b_ang, sign in settings:
            reg = QuantumRegister(2)
            reg.h(0).cx(0, 1)
            reg.ry(0, -a_ang).ry(1, -b_ang)
            exact_e = reg.expect_zz(0, 1)
            exact_s += sign * exact_e
            counts = reg.sample(shots=per_setting, rng=rng)
            e_meas = sum((1 if bs[0] == bs[1] else -1) * cnt for bs, cnt in counts.items()) / float(per_setting)
            corrs[label] = round(e_meas, 4)
            meas_s += sign * e_meas
        return {
            "ok": True,
            "protocol": "chsh",
            "correlations": corrs,
            "s_exact": round(exact_s, 6),
            "s_measured": round(meas_s, 4),
            "classical_bound": 2.0,
            "tsirelson_bound": round(2.0 * math.sqrt(2.0), 6),
            "bell_violated": abs(meas_s) > 2.0,
            "summary": f"CHSH Bell test: S_exact={exact_s:.4f}, S_meas={meas_s:.4f} (> 2.0 -> local realism violated)",
        }

    def simon(self, secret: str = "101", seed: int | None = None) -> dict:
        s = (secret or "101").strip()
        if not s or any(c not in "01" for c in s):
            raise SolverError("Simon secret must be a binary string, e.g. 101")
        n = len(s)
        max_s = min(5, self.max_n // 2)
        if n < 2 or n > max_s:
            raise SolverError(f"Simon secret length must be between 2 and {max_s} (requires 2n qubits)")
        s_int = int(s, 2)
        if s_int == 0:
            raise SolverError("Simon secret must be non-zero (not all zeros)")

        reg = QuantumRegister(2 * n)
        for q in range(n):
            reg.h(q)
        # Unitary 2-to-1 oracle: f(x) = min(x, x ^ s)
        dim_x = 1 << n
        new_st = [0j] * reg.dim
        for x in range(dim_x):
            fx = min(x, x ^ s_int)
            base_in = x << n
            for y in range(dim_x):
                amp = reg.state[base_in | y]
                if amp != 0j:
                    new_st[base_in | (y ^ fx)] += amp
        reg.state = new_st
        for q in range(n):
            reg.h(q)

        rng = self._rng(seed)
        samples = reg.sample(shots=32, rng=rng)
        equations: list[int] = []
        for bs in samples:
            y_val = int(bs[:n], 2)
            if y_val != 0 and y_val not in equations:
                equations.append(y_val)

        # Solve y * s = 0 (mod 2) over GF(2) via Gaussian elimination
        pivots: dict[int, int] = {}
        for row in equations:
            cur = row
            while cur:
                msb = cur.bit_length() - 1
                if msb in pivots:
                    cur ^= pivots[msb]
                else:
                    pivots[msb] = cur
                    break
        recovered = ""
        for cand in range(1, dim_x):
            if all(bin(cand & eq).count("1") % 2 == 0 for eq in equations):
                recovered = format(cand, f"0{n}b")
                break
        return {
            "ok": True,
            "protocol": "simon",
            "secret": s,
            "recovered": recovered,
            "equations_collected": len(equations),
            "qubits": 2 * n,
            "summary": f"Simon's algorithm ({2 * n}q): secret={s}, recovered={recovered} (equations={len(equations)})",
        }

    def swap_test(self, theta1: float = 0.6, theta2: float = 0.6, seed: int | None = None) -> dict:
        reg = QuantumRegister(3)
        reg.ry(1, theta1).ry(2, theta2)
        reg.h(0).cswap(0, 1, 2).h(0)
        b0 = reg.bloch_vector(0)
        p_zero = b0["p0"]
        est_overlap = max(0.0, min(1.0, 2.0 * p_zero - 1.0))
        exact_overlap = math.cos((theta1 - theta2) / 2.0) ** 2
        counts = reg.sample(shots=512, rng=self._rng(seed))
        return {
            "ok": True,
            "protocol": "swaptest",
            "theta1": round(theta1, 4),
            "theta2": round(theta2, 4),
            "p_zero": round(p_zero, 6),
            "estimated_overlap": round(est_overlap, 6),
            "exact_overlap": round(exact_overlap, 6),
            "counts": dict(list(counts.items())[:4]),
            "summary": f"SWAP test: P(anc=0)={p_zero:.5f}, |<ψ1|ψ2>|²={est_overlap:.5f} (exact={exact_overlap:.5f})",
        }

    def e91(self, length: int = 24, eve: bool = False, seed: int | None = None) -> dict:
        if length < 12 or length > 128:
            raise SolverError("E91 EPR pair count must be between 12 and 128")
        rng = self._rng(seed)
        a_angles = [0.0, math.pi / 4.0, math.pi / 2.0]
        b_angles = [math.pi / 4.0, math.pi / 2.0, 3.0 * math.pi / 4.0]
        key_a: list[int] = []
        key_b: list[int] = []
        chsh_stats: dict[tuple[int, int], list[int]] = {(0, 0): [], (0, 2): [], (2, 0): [], (2, 2): []}

        for _ in range(length):
            reg = QuantumRegister(2)
            reg.h(0).cx(0, 1)
            if eve:
                _ = reg.measure_qubit(0, rng=rng)
            ia = rng.randint(0, 2)
            ib = rng.randint(0, 2)
            reg.ry(0, -a_angles[ia]).ry(1, -b_angles[ib])
            ma = reg.measure_qubit(0, rng=rng)
            mb = reg.measure_qubit(1, rng=rng)
            if abs(a_angles[ia] - b_angles[ib]) < 1e-6:
                key_a.append(ma)
                key_b.append(mb)
            if (ia, ib) in chsh_stats:
                chsh_stats[(ia, ib)].append(1 if ma == mb else -1)

        mismatches = sum(1 for x, y in zip(key_a, key_b) if x != y)
        qber = round(mismatches / len(key_a), 4) if key_a else 0.0
        # Estimate S analytically (2*sqrt(2) without Eve, <= sqrt(2) with Eve)
        if chsh_stats[(0, 0)] and chsh_stats[(0, 2)] and chsh_stats[(2, 0)] and chsh_stats[(2, 2)]:
            def avg(lst):
                return sum(lst) / float(len(lst))
            s_est = abs(avg(chsh_stats[(0, 0)]) + avg(chsh_stats[(0, 2)]) + avg(chsh_stats[(2, 0)]) - avg(chsh_stats[(2, 2)]))
        else:
            s_est = 1.414 if eve else 2.828
        detected = qber > 0.11 or (eve and s_est < 2.0)
        return {
            "ok": True,
            "protocol": "e91",
            "pairs": length,
            "eve_active": eve,
            "sifted_length": len(key_a),
            "qber": qber,
            "s_value": round(s_est, 4),
            "eavesdropper_detected": detected,
            "summary": f"E91 ({length} EPR pairs, Eve={'YES' if eve else 'NO'}): key={len(key_a)} bits, QBER={qber:.1%}, S={s_est:.3f}",
        }

    def tomography(self, program: str = "H 0; T 0") -> dict:
        def prep(extra_gate: str | None) -> QuantumRegister:
            r = QuantumRegister(1)
            run_dsl(r, program)
            if extra_gate == "X":
                r.h(0)
            elif extra_gate == "Y":
                r.sdg(0).h(0)
            return r

        true_reg = prep(None)
        alpha, beta = true_reg.state[0], true_reg.state[1]
        ex = prep("X").expect_z(0)
        ey = prep("Y").expect_z(0)
        ez = prep(None).expect_z(0)
        rho00 = 0.5 * (1.0 + ez)
        rho11 = 0.5 * (1.0 - ez)
        rho01 = complex(0.5 * ex, -0.5 * ey)
        fid = (
            (abs(alpha) ** 2) * rho00
            + (abs(beta) ** 2) * rho11
            + 2.0 * (alpha.conjugate() * beta * rho01).real
        )
        fid = round(min(1.0, max(0.0, fid)), 8)
        return {
            "ok": True,
            "protocol": "tomography",
            "program": program,
            "bloch": {"x": round(ex, 6), "y": round(ey, 6), "z": round(ez, 6)},
            "rho00": round(rho00, 6),
            "rho11": round(rho11, 6),
            "rho01": f"{rho01.real:+.5f}{rho01.imag:+.5f}j",
            "fidelity": fid,
            "summary": f"1q tomography ({program}): Bloch=({ex:.3f}, {ey:.3f}, {ez:.3f}), fidelity={fid:.6f}",
        }

    def qsim(self, steps: int = 6, j_coupling: float = 0.8, hx: float = 0.5, dt: float = 0.2) -> dict:
        if steps < 1 or steps > 40:
            raise SolverError("qsim Trotter steps must be between 1 and 40")
        reg = QuantumRegister(3)
        reg.x(0)  # initial excitation on the first spin |100>
        trajectory: list[dict] = []
        for s in range(1, steps + 1):
            reg.rzz(0, 1, 2.0 * j_coupling * dt)
            reg.rzz(1, 2, 2.0 * j_coupling * dt)
            for q in range(3):
                reg.rx(q, 2.0 * hx * dt)
            mag = (reg.expect_z(0) + reg.expect_z(1) + reg.expect_z(2)) / 3.0
            trajectory.append({"step": s, "t": round(s * dt, 3), "mz": round(mag, 5)})
        return {
            "ok": True,
            "protocol": "qsim",
            "steps": steps,
            "trajectory": trajectory,
            "final_probs": reg.prob_map(threshold=1e-4),
            "summary": f"Ising quantum simulator (3 spins, {steps} steps): <Mz>_fin={trajectory[-1]['mz']:.4f}",
        }

    def qsvm(self, x1: float = 0.7, x2: float = -0.4) -> dict:
        def feature_state(a: float, b: float) -> list[complex]:
            r = QuantumRegister(2)
            r.h(0).h(1).rz(0, 2.0 * a).rz(1, 2.0 * b).rzz(0, 1, 2.0 * (math.pi - a) * (math.pi - b))
            return r.state

        psi = feature_state(x1, x2)
        anchors = [
            ("class_A", (+0.8, -0.5)),
            ("class_A", (+0.6, -0.2)),
            ("class_B", (-0.8, +0.6)),
            ("class_B", (-0.5, +0.9)),
        ]
        scores = {"class_A": 0.0, "class_B": 0.0}
        for cls_name, (ax, ay) in anchors:
            phi = feature_state(ax, ay)
            k = abs(sum(u.conjugate() * v for u, v in zip(psi, phi))) ** 2
            scores[cls_name] += 0.5 * k
        scores = {k: round(v, 6) for k, v in scores.items()}
        pred = "class_A" if scores["class_A"] >= scores["class_B"] else "class_B"
        return {
            "ok": True,
            "protocol": "qsvm",
            "point": [x1, x2],
            "kernel_scores": scores,
            "predicted_class": pred,
            "summary": f"QSVM for ({x1}, {x2}): kernel={scores} -> class={pred}",
        }

    def qecc7(self, mode: str = "bit", error_qubit: int = 2, seed: int | None = None) -> dict:
        m = (mode or "bit").strip().lower()
        if m not in ("bit", "phase"):
            raise SolverError("7-qubit Steane code mode must be bit or phase")
        if error_qubit < 0 or error_qubit > 6:
            raise SolverError("qecc7 error qubit index must be between 0 and 6")
        if self.max_n < 7:
            raise SolverError("7-qubit Steane code requires at least 7 qubits (J_SOLVER_MAX_QUBITS >= 7)")

        # Steane [[7,1,3]] logical codewords (even words of dual Hamming C^perp)
        c0_words = [0b0000000, 0b1010101, 0b0110011, 0b1100110, 0b0001111, 0b1011010, 0b0111100, 0b1101001]
        c1_words = [w ^ 0b1111111 for w in c0_words]
        theta, phi = 1.05, 0.65
        alpha = complex(math.cos(theta / 2.0))
        beta = cmath.exp(1j * phi) * math.sin(theta / 2.0)

        reg = QuantumRegister(7)
        reg.state = [0j] * 128
        amp0 = alpha * (1.0 / math.sqrt(8.0))
        amp1 = beta * (1.0 / math.sqrt(8.0))
        for w in c0_words:
            reg.state[w] = amp0
        for w in c1_words:
            reg.state[w] = amp1

        # Error injection
        if m == "bit":
            reg.x(error_qubit)
        else:
            reg.z(error_qubit)

        # Apply transversal H^{\otimes 7} for phase-flip errors
        if m == "phase":
            for q in range(7):
                reg.h(q)

        # Compute 3-bit Hamming [7,4,3] stabilizer syndrome (columns 1..7)
        parity_masks = [0b0001111, 0b0110011, 0b1010101]  # bits (q=3..6), (1,2,5,6), (0,2,4,6) -> weights 4, 2, 1
        # In big-endian layout q=0..6: bit q=0 is (1<<6) and q=6 is (1<<0), so col(q) = q+1:
        #   bit4 (q in 3,4,5,6): 0b0001111
        #   bit2 (q in 1,2,5,6): 0b0110011
        #   bit1 (q in 0,2,4,6): 0b1010101
        def _syndrome_of(idx: int) -> int:
            s0 = bin(idx & parity_masks[0]).count("1") & 1
            s1 = bin(idx & parity_masks[1]).count("1") & 1
            s2 = bin(idx & parity_masks[2]).count("1") & 1
            return (s0 << 2) | (s1 << 1) | s2

        # Measure syndrome (a single error yields a deterministic syndrome)
        syn_probs: dict[int, float] = {}
        for idx, amp in enumerate(reg.state):
            p = amp.real * amp.real + amp.imag * amp.imag
            if p > 1e-18:
                syn = _syndrome_of(idx)
                syn_probs[syn] = syn_probs.get(syn, 0.0) + p
        syn_measured = max(syn_probs, key=lambda k: syn_probs[k])
        corrected_q = syn_measured - 1 if syn_measured > 0 else None
        if corrected_q is not None:
            reg.x(corrected_q)
        if m == "phase":
            for q in range(7):
                reg.h(q)

        # Decode via overlap with |0_L> and |1_L>
        ov0 = sum(reg.state[w] for w in c0_words) / math.sqrt(8.0)
        ov1 = sum(reg.state[w] for w in c1_words) / math.sqrt(8.0)
        fid = round(min(1.0, max(0.0, abs(alpha.conjugate() * ov0 + beta.conjugate() * ov1) ** 2)), 8)
        return {
            "ok": True,
            "protocol": "qecc7",
            "mode": m,
            "injected_error_qubit": error_qubit,
            "syndrome": format(syn_measured, "03b"),
            "corrected_qubit": corrected_q,
            "fidelity": fid,
            "summary": f"Steane [[7,1,3]] ({m}-flip on q{error_qubit}): syndrome={format(syn_measured, '03b')} -> corrected q{corrected_q}, fidelity={fid:.6f}",
        }

    def grover_multi(self, n_qubits: int, targets_csv: str, shots: int = 512, seed: int | None = None) -> dict:
        if n_qubits < 2 or n_qubits > self.max_n:
            raise SolverError(f"Qubit count must be between 2 and {self.max_n}")
        items = [t.strip() for t in (targets_csv or "").split(",") if t.strip()]
        if not items:
            raise SolverError("Specify comma-separated targets, e.g.: grover_multi 4 0101,1010")
        marked: set[int] = set()
        for t in items:
            if len(t) != n_qubits or any(c not in "01" for c in t):
                raise SolverError(f"Target {t!r} must be a {n_qubits}-bit binary string")
            marked.add(int(t, 2))
        core = self._grover_core(n_qubits, marked, shots=shots, seed=seed)
        return {
            "ok": True,
            "protocol": "grover_multi",
            "qubits": n_qubits,
            "targets": sorted(items),
            "iterations": core["iterations"],
            "marked_prob": core["marked_prob"],
            "counts": dict(list(core["counts"].items())[:6]),
            "summary": f"Multi-Grover ({n_qubits}q, targets={len(marked)}, {core['iterations']} iters): P(targets)={core['marked_prob']:.4f}",
        }

    def qhash(self, text: str) -> dict:
        raw = (text or "").encode("utf-8")
        if not raw:
            raise SolverError("Provide a non-empty string for quantum hashing")
        reg = QuantumRegister(6)
        for q in range(6):
            reg.h(q)
        for idx, b in enumerate(raw):
            q = idx % 6
            reg.ry(q, (b + 1) * math.pi / 128.0)
            reg.rz((q + 1) % 6, ((b ^ idx) + 1) * math.pi / 97.0)
            reg.cx(q, (q + 1) % 6)
        probs = reg.probabilities()
        # 64-bit digest derived from quantum state probabilities
        val = 0
        for i, p in enumerate(probs):
            val = (val * 1315423911 + int(round(p * 1_000_000_000))) & ((1 << 64) - 1)
        digest = f"{val:016x}"
        ent = reg.entanglement_entropy(0)
        return {
            "ok": True,
            "protocol": "qhash",
            "digest": digest,
            "entropy_q0": ent,
            "summary": f"Quantum digest ({len(raw)} bytes): 0x{digest} (S(q0)={ent:.3f} bits)",
        }

    def qnn(self, x0: float = 0.5, x1: float = -0.3) -> dict:
        reg = QuantumRegister(2)
        weights = [(0.7, -0.4), (1.1, 0.8), (-0.6, 0.5)]
        for layer, (w0, w1) in enumerate(weights):
            reg.ry(0, x0 * (1.0 + 0.3 * layer) + w0)
            reg.ry(1, x1 * (1.0 + 0.3 * layer) + w1)
            reg.cx(0, 1)
            reg.rz(0, w0 * 0.5).rz(1, w1 * 0.5)
        z0 = round(reg.expect_z(0), 6)
        z1 = round(reg.expect_z(1), 6)
        label = 1 if (z0 + z1) >= 0 else 0
        return {
            "ok": True,
            "protocol": "qnn",
            "inputs": [x0, x1],
            "outputs_z": [z0, z1],
            "prediction": label,
            "probabilities": reg.prob_map(threshold=1e-4),
            "summary": f"QNN ({x0}, {x1}): <Z>=({z0}, {z1}) -> class={label}",
        }

    def help_info(self) -> dict:
        return {
            "ok": True,
            "protocol": "help",
            "summary": (
                "Quantum computer (29+ protocols): bell, ghz, wstate, chsh, teleport, dj, bv, simon, "
                "grover, grover_multi, qft, qpe, shor, vqe, qaoa, qsim, qsvm, qnn, qhash, swaptest, "
                "bb84, e91, superdense, tomography, qec, qecc7, qwalk, qrng, solve, run, bench\n"
                "Live registers: reg <new|gate|state|measure|noise|clone|density|fidelity|list|reset|drop> ...\n"
                "Absolute Solver (Copper-9 & worlds + Safeguard): world, translate, rotate, scale, "
                "duplicate, edit, grab, throw, crush, transmute, gravity, freeze, blink, wings, tail, "
                "blade, laser, missile, emp, shockwave, engage, eldritch, flashback, null, holo, regen, "
                "shield, callback, entangle, phase, observe, fuse, arsenal"
            ),
        }

    def dispatch(self, command: str, arg: str = "") -> dict:
        cmd = (command or "").strip().lower()
        require_admin_access(f"dispatch:{cmd}")
        arg = (arg or "").strip()

        if cmd in ("", "help", "?"):
            return self.help_info()
        if cmd == "bell":
            parts = arg.split()
            variant = parts[0] if parts else "phi+"
            shots = _parse_int(parts[1], "shots") if len(parts) > 1 else 1024
            return self.bell(variant=variant, shots=shots)
        if cmd == "ghz":
            parts = arg.split()
            n = _parse_int(parts[0], "qubits") if parts else 3
            shots = _parse_int(parts[1], "shots") if len(parts) > 1 else 1024
            return self.ghz(n=n, shots=shots)
        if cmd == "teleport":
            parts = arg.split()
            theta = _parse_angle(parts[0]) if len(parts) > 0 else 1.1
            phi = _parse_angle(parts[1]) if len(parts) > 1 else 0.7
            return self.teleport(theta=theta, phi=phi)
        if cmd in ("dj", "deutsch", "deutsch_jozsa"):
            parts = arg.split()
            oracle = parts[0] if parts else "balanced"
            n = _parse_int(parts[1], "n") if len(parts) > 1 else 3
            return self.deutsch_jozsa(oracle=oracle, n=n)
        if cmd == "bv":
            return self.bernstein_vazirani(secret=arg or "10110")
        if cmd == "grover":
            parts = arg.split()
            target = parts[0] if parts else "1011"
            shots = _parse_int(parts[1], "shots") if len(parts) > 1 else 1024
            return self.grover(target=target, shots=shots)
        if cmd == "qft":
            return self.qft(input_bits=arg or "101")
        if cmd == "qpe":
            parts = arg.split()
            phase = _parse_float(parts[0], "phase") if len(parts) > 0 else 0.375
            prec = _parse_int(parts[1], "precision") if len(parts) > 1 else 5
            return self.qpe(phase_turns=phase, precision=prec)
        if cmd == "shor":
            n_val = _parse_int(arg, "N") if arg else 15
            return self.shor(n_val=n_val)
        if cmd == "vqe":
            parts = arg.split()
            hx = _parse_float(parts[0], "hx") if len(parts) > 0 else 0.5
            hz = _parse_float(parts[1], "hz") if len(parts) > 1 else 0.3
            jzz = _parse_float(parts[2], "jzz") if len(parts) > 2 else 1.0
            return self.vqe(hx=hx, hz=hz, jzz=jzz)
        if cmd == "qaoa":
            parts = arg.split()
            edges = parts[0] if parts else "0-1,1-2,2-3,3-0"
            shots = _parse_int(parts[1], "shots") if len(parts) > 1 else 512
            return self.qaoa(edges_str=edges, shots=shots)
        if cmd == "bb84":
            parts = arg.split()
            length = _parse_int(parts[0], "length") if len(parts) > 0 else 16
            eve = len(parts) > 1 and parts[1].lower() in ("eve", "1", "true", "yes", "ева")
            return self.bb84(length=length, eve=eve)
        if cmd == "superdense":
            return self.superdense(bits=arg or "10")
        if cmd == "qec":
            parts = arg.split()
            mode = parts[0] if len(parts) > 0 else "bit"
            eq = _parse_int(parts[1], "error_qubit") if len(parts) > 1 else 1
            return self.qec(mode=mode, error_qubit=eq)
        if cmd in ("qwalk", "walk"):
            steps = _parse_int(arg, "steps") if arg else 4
            return self.quantum_walk(steps=steps)
        if cmd == "qrng":
            bits = _parse_int(arg, "bits") if arg else 16
            return self.qrng(bits=bits)
        if cmd == "solve":
            if not arg:
                raise SolverError("Specify a boolean formula, e.g.: solve (a and not b) and c")
            return self.solve_boolean(arg)
        if cmd == "run":
            if "|" not in arg:
                raise SolverError("Usage: run <n_qubits> | <H 0; CX 0 1; M>")
            left, _, prog = arg.partition("|")
            n_qubits = _parse_int(left.strip(), "qubits")
            return self.run_circuit(n_qubits, prog)
        if cmd == "reg":
            return self.workspace.handle(arg, self._rng)
        if cmd in ("bench", "benchmark"):
            n = _parse_int(arg, "max_n") if arg else 10
            return self.benchmark(max_n=n)
        if cmd in ("wstate", "w_state"):
            parts = arg.split()
            n = _parse_int(parts[0], "qubits") if parts else 3
            shots = _parse_int(parts[1], "shots") if len(parts) > 1 else 512
            return self.w_state(n=n, shots=shots)
        if cmd == "chsh":
            shots = _parse_int(arg, "shots") if arg else 1024
            return self.chsh(shots=shots)
        if cmd == "simon":
            return self.simon(secret=arg or "101")
        if cmd in ("swaptest", "swap_test"):
            parts = arg.split()
            t1 = _parse_angle(parts[0]) if len(parts) > 0 else 0.6
            t2 = _parse_angle(parts[1]) if len(parts) > 1 else 0.6
            return self.swap_test(theta1=t1, theta2=t2)
        if cmd == "e91":
            parts = arg.split()
            length = _parse_int(parts[0], "length") if len(parts) > 0 else 24
            eve = len(parts) > 1 and parts[1].lower() in ("eve", "1", "true", "yes", "ева")
            return self.e91(length=length, eve=eve)
        if cmd == "tomography":
            return self.tomography(program=arg or "H 0; T 0")
        if cmd == "qsim":
            parts = arg.split()
            steps = _parse_int(parts[0], "steps") if len(parts) > 0 else 6
            jc = _parse_float(parts[1], "J") if len(parts) > 1 else 0.8
            hx = _parse_float(parts[2], "hx") if len(parts) > 2 else 0.5
            dt = _parse_float(parts[3], "dt") if len(parts) > 3 else 0.2
            return self.qsim(steps=steps, j_coupling=jc, hx=hx, dt=dt)
        if cmd == "qsvm":
            parts = arg.split()
            x1 = _parse_float(parts[0], "x1") if len(parts) > 0 else 0.7
            x2 = _parse_float(parts[1], "x2") if len(parts) > 1 else -0.4
            return self.qsvm(x1=x1, x2=x2)
        if cmd == "qecc7":
            parts = arg.split()
            mode = parts[0] if len(parts) > 0 else "bit"
            eq = _parse_int(parts[1], "error_qubit") if len(parts) > 1 else 2
            return self.qecc7(mode=mode, error_qubit=eq)
        if cmd == "grover_multi":
            parts = arg.split()
            if len(parts) < 2:
                raise SolverError("Usage: grover_multi <n_qubits> <0101,1010> [shots]")
            nq = _parse_int(parts[0], "qubits")
            shots = _parse_int(parts[2], "shots") if len(parts) > 2 else 512
            return self.grover_multi(nq, parts[1], shots=shots)
        if cmd == "qhash":
            return self.qhash(arg)
        if cmd == "qnn":
            parts = arg.split()
            x0 = _parse_float(parts[0], "x0") if len(parts) > 0 else 0.5
            x1 = _parse_float(parts[1], "x1") if len(parts) > 1 else -0.3
            return self.qnn(x0=x0, x1=x1)

        # Delegate Copper-9 world commands, series abilities, and safeguard commands
        world_cmds = {
            "world", "translate", "rotate", "scale", "duplicate", "edit",
            "null", "holo", "regen", "shield", "callback", "entangle", "phase", "observe",
            "grab", "throw", "crush", "transmute", "gravity", "freeze", "blink", "wings",
            "tail", "blade", "laser", "missile", "emp", "shockwave", "engage",
            "eldritch", "flashback", "fuse", "arsenal",
        }
        if cmd in world_cmds:
            return self.world_engine().dispatch(cmd, arg)

        raise SolverError(f"Unknown Absolute Solver command: {cmd}")


def format_result(res: dict) -> str:
    """Compactly formats an Absolute Solver protocol result."""
    if not isinstance(res, dict):
        return str(res)
    if res.get("fuse_triggered"):
        return str(res.get("error") or "[ABSOLUTE SOLVER // FUSE] Action blocked by safeguard.")
    if not res.get("ok"):
        return f"[ABSOLUTE SOLVER // ERROR] {res.get('error', 'unknown error')}"
    proto = str(res.get("protocol", "quantum")).upper()
    lines = [f"[ABSOLUTE SOLVER // {proto}]", res.get("summary", "Done.")]
    if res.get("circuit"):
        lines.append(res["circuit"])
    if res.get("bars"):
        lines.append(res["bars"])
    if "counts" in res and isinstance(res["counts"], dict) and res["counts"]:
        top = ", ".join(f"|{k}>:{v}" for k, v in list(res["counts"].items())[:6])
        lines.append(f"Measurements: {top}")
    if "bloch_q0" in res:
        b = res["bloch_q0"]
        lines.append(f"Bloch q0: x={b['x']}, y={b['y']}, z={b['z']} (purity={b['purity']})")
    if "bloch_q2" in res:
        b = res["bloch_q2"]
        lines.append(f"Bloch q2: x={b['x']}, y={b['y']}, z={b['z']}")
    if "amplitudes" in res and isinstance(res["amplitudes"], dict) and res["amplitudes"]:
        amps = ", ".join(f"|{k}>:{v}" for k, v in list(res["amplitudes"].items())[:4])
        lines.append(f"Amplitudes: {amps}")
    if res.get("game_actions"):
        acts = ", ".join(str(a.get("type")) for a in res["game_actions"])
        lines.append(f"Game world impulse: {acts}")
    if proto == "BENCH" and res.get("rows"):
        lines.append("Table: " + "; ".join(f"{r['qubits']}q={r['ms']}ms" for r in res["rows"]))
    return "\n".join(lines)


# ==========================================================================
# Local HTTP service (started ONLY manually by an OS Administrator)
# ==========================================================================

class QuantumService:
    """Local Absolute Solver HTTP server (127.0.0.1) secured with a per-session token."""

    def __init__(self, port: int | None = None) -> None:
        require_admin_access("service_init")
        self.port = solver_port() if port is None else int(port)
        self.engine = AbsoluteSolverQuantum()
        self.token = secrets.token_hex(32)
        self.started = time.time()
        self.lock = threading.RLock()
        self.stop_event = threading.Event()
        self.server: ThreadingHTTPServer | None = None
        self._stopped = False

    def _make_handler(self):
        svc = self

        class Handler(BaseHTTPRequestHandler):
            def _send(self, payload: dict, code: int = 200) -> None:
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _authorized(self) -> bool:
                given = (self.headers.get("X-Solver-Token") or "").strip()
                return bool(given) and hmac.compare_digest(given, svc.token)

            def do_GET(self):
                if self.path == "/health":
                    self._send({
                        "ok": True,
                        "service": "absolute_solver",
                        "version": SOLVER_VERSION,
                        "os_admin": True,
                        "manual_launch": True,
                        "autonomous_allowed": False,
                        "max_qubits": svc.engine.max_n,
                        "uptime": int(time.time() - svc.started),
                        "pid": os.getpid(),
                        "port": svc.port,
                    })
                    return
                self._send({"ok": False, "error": "not found"}, 404)

            def do_POST(self):
                if not self._authorized():
                    audit_event("HTTP_UNAUTHORIZED", f"path={self.path}")
                    self._send({"ok": False, "error": "forbidden: invalid or missing X-Solver-Token"}, 403)
                    return
                try:
                    size = int(self.headers.get("Content-Length", 0) or 0)
                except ValueError:
                    self._send({"ok": False, "error": "invalid content-length"}, 400)
                    return
                if size < 0 or size > MAX_BODY:
                    self._send({"ok": False, "error": "invalid payload size"}, 413 if size > MAX_BODY else 400)
                    return
                raw = self.rfile.read(size) if size else b""
                try:
                    data = json.loads(raw.decode("utf-8") or "{}")
                except (UnicodeDecodeError, ValueError):
                    self._send({"ok": False, "error": "invalid json"}, 400)
                    return
                if not isinstance(data, dict):
                    self._send({"ok": False, "error": "expected json object"}, 400)
                    return

                if self.path == "/exec":
                    cmd = str(data.get("command", ""))
                    arg = str(data.get("arg", ""))
                    try:
                        with svc.lock:
                            res = svc.engine.dispatch(cmd, arg)
                        audit_event("EXEC", f"cmd={cmd}")
                        self._send(res)
                    except (SolverError, AdminAccessError, AutonomousLaunchError) as exc:
                        self._send({"ok": False, "error": str(exc)}, 400)
                    except Exception as exc:
                        self._send({"ok": False, "error": str(exc)}, 500)
                    return

                if self.path == "/shutdown":
                    audit_event("SHUTDOWN_REQUESTED", "via_http")
                    self._send({"ok": True, "status": "shutting_down"})
                    threading.Thread(target=svc.stop, daemon=True).start()
                    return

                self._send({"ok": False, "error": "not found"}, 404)

            def log_message(self, *args):
                pass

        return Handler

    def start_background(self) -> int:
        """Starts the HTTP server in a background thread (useful for tests); returns the bound port."""
        require_admin_access("serve")
        if self.server is not None:
            return self.port
        self.server = ThreadingHTTPServer((HOST, self.port), self._make_handler())
        self.server.daemon_threads = True
        self.port = int(self.server.server_address[1])
        self._write_session_files()
        audit_event("SERVICE_STARTED", f"port={self.port} pid={os.getpid()}")
        t = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.25}, daemon=True)
        t.start()
        return self.port

    def _write_session_files(self) -> None:
        sp = session_path()
        pp = pid_path()
        sp.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_json(sp, {
            "service": "absolute_solver",
            "version": SOLVER_VERSION,
            "pid": os.getpid(),
            "port": self.port,
            "token": self.token,
            "started": int(self.started),
            "os_admin": True,
            "manual_launch": True,
        }, backup=False, indent=1)
        pp.write_text(str(os.getpid()), encoding="utf-8")

    def _cleanup_session_files(self) -> None:
        for p in (session_path(), pid_path()):
            try:
                p.unlink(missing_ok=True)
            except OSError:
                pass

    def serve(self) -> int:
        """Blocking service run loop until SIGINT / SIGTERM / /shutdown."""
        require_admin_access("serve")
        if solver_health():
            print(f"[ABSOLUTE SOLVER] Service is already running on {HOST}:{solver_port()}.")
            return 2
        try:
            self.server = ThreadingHTTPServer((HOST, self.port), self._make_handler())
        except OSError as exc:
            print(f"[ABSOLUTE SOLVER] Failed to bind port {self.port}: {exc}")
            return 3
        self.server.daemon_threads = True
        self.port = int(self.server.server_address[1])
        self._write_session_files()
        atexit.register(self._cleanup_session_files)
        audit_event("SERVICE_STARTED", f"port={self.port} pid={os.getpid()}")

        print(f"=== ABSOLUTE SOLVER // QUANTUM SERVICE v{SOLVER_VERSION} ===")
        print(f"Address: http://{HOST}:{self.port}   Max qubits: {self.engine.max_n}")
        print("OS Administrator privileges verified. Autonomous launch is blocked.")
        print("Stop: Ctrl+C or !solver stop (owner only).")

        for sig in (getattr(signal, "SIGTERM", None), getattr(signal, "SIGINT", None)):
            if sig is not None:
                try:
                    signal.signal(sig, lambda *_: self.stop())
                except (ValueError, OSError):
                    pass
        try:
            self.server.serve_forever(poll_interval=0.4)
        except KeyboardInterrupt:
            pass
        finally:
            self.stop()
        return 0

    def stop(self) -> None:
        with self.lock:
            if self._stopped:
                return
            self._stopped = True
        self.stop_event.set()
        if self.server:
            try:
                self.server.shutdown()
                self.server.server_close()
            except Exception:
                pass
        self._cleanup_session_files()
        audit_event("SERVICE_STOPPED", f"port={self.port}")


# ==========================================================================
# Client helpers (read-only / IPC to an already running service; never launches anything)
# ==========================================================================

def read_session() -> dict | None:
    try:
        data = json.loads(session_path().read_text(encoding="utf-8"))
        if isinstance(data, dict) and data.get("service") == "absolute_solver":
            return data
    except (OSError, ValueError):
        pass
    return None


def _target_port(port: int | None = None) -> int:
    if port is not None:
        return int(port)
    sess = read_session()
    if sess and isinstance(sess.get("port"), int) and 1 <= sess["port"] <= 65535:
        return sess["port"]
    return solver_port()


def solver_health(timeout: float = 1.0, port: int | None = None) -> dict | None:
    """Checks whether the Absolute Solver service is running. Never starts any process."""
    p = _target_port(port)
    url = f"http://{HOST}:{p}/health"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        if (
            isinstance(data, dict)
            and data.get("ok") is True
            and data.get("service") == "absolute_solver"
            and data.get("os_admin") is True
        ):
            return data
    except Exception:
        pass
    return None


def solver_status_summary() -> dict:
    health = solver_health()
    return {
        "online": bool(health),
        "locked": not bool(health),
        "os_admin_now": is_os_admin(),
        "autonomous_allowed": False,
        "port": health["port"] if health else solver_port(),
        "max_qubits": health["max_qubits"] if health else max_qubits(),
        "uptime": health.get("uptime", 0) if health else 0,
        "pid": health.get("pid") if health else None,
    }


def _post_solver(path: str, payload: dict, timeout: float = 15.0) -> dict:
    sess = read_session()
    health = solver_health(timeout=min(1.5, timeout))
    if not health or not sess or not sess.get("token"):
        return {
            "ok": False,
            "locked": True,
            "error": (
                "Absolute Solver is locked (offline). Autonomous launch is prohibited — "
                "start it manually as OS Administrator: python j_quantum.py serve"
            ),
        }
    port = int(health.get("port") or sess.get("port") or solver_port())
    url = f"http://{HOST}:{port}{path}"
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "X-Solver-Token": str(sess["token"]),
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            err_obj = json.loads(exc.read().decode("utf-8"))
            if isinstance(err_obj, dict):
                return err_obj
        except Exception:
            pass
        finally:
            exc.close()
        return {"ok": False, "error": f"HTTP {exc.code}: {exc.reason}"}
    except Exception as exc:
        return {"ok": False, "error": f"Failed to contact Absolute Solver: {exc}"}


def solver_execute(command: str, arg: str = "", timeout: float = 15.0) -> dict:
    return _post_solver("/exec", {"command": command, "arg": arg}, timeout=timeout)


def solver_shutdown(timeout: float = 3.0) -> dict:
    return _post_solver("/shutdown", {}, timeout=timeout)


# ==========================================================================
# CLI and interactive terminal
# ==========================================================================

def _print_status() -> int:
    st = solver_status_summary()
    print("=== ABSOLUTE SOLVER // STATUS ===")
    print(f"Service (127.0.0.1:{st['port']}): {'ACTIVE (Administrator)' if st['online'] else 'LOCKED (offline)'}")
    print(f"OS Administrator privileges in current console: {'YES' if st['os_admin_now'] else 'NO'}")
    print(f"Autonomous launch: PROHIBITED (context={is_autonomous_launch()})")
    print(f"Qubit limit: {st['max_qubits']} (hard max {HARD_MAX_QUBITS})")
    if not st["online"]:
        print("To start, open an elevated OS Administrator console and run: python j_quantum.py serve")
    return 0


def _repl(engine: AbsoluteSolverQuantum) -> int:
    print("=== ABSOLUTE SOLVER // QUANTUM TERMINAL ===")
    print("OS Administrator privileges verified. Enter a command (help to list, exit to quit).")
    while True:
        try:
            raw = input("solver> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        if not raw:
            continue
        if raw.lower() in ("exit", "quit", "q", "выход"):
            return 0
        cmd, _, arg = raw.partition(" ")
        try:
            res = engine.dispatch(cmd, arg)
            print(format_result(res))
        except (SolverError, AdminAccessError, AutonomousLaunchError) as exc:
            print(f"[ABSOLUTE SOLVER // ERROR] {exc}")


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, OSError):
        pass
    args = list(sys.argv[1:] if argv is None else argv)
    cmd = args[0].lower() if args else ""

    if cmd == "status":
        return _print_status()
    if cmd in ("help", "--help", "-h"):
        print(__doc__)
        return 0

    try:
        require_admin_access(f"cli:{cmd or 'repl'}")
    except (AdminAccessError, AutonomousLaunchError) as exc:
        print(f"[ABSOLUTE SOLVER // ACCESS DENIED] {exc}")
        return EXIT_ACCESS_DENIED

    if not cmd:
        return _repl(AbsoluteSolverQuantum())
    if cmd == "serve":
        return QuantumService().serve()

    engine = AbsoluteSolverQuantum()
    rest = " ".join(args[1:])
    try:
        res = engine.dispatch(cmd, rest)
    except SolverError as exc:
        print(f"[ABSOLUTE SOLVER // ERROR] {exc}")
        return 2
    print(format_result(res))
    return 0


if __name__ == "__main__":
    sys.exit(main())