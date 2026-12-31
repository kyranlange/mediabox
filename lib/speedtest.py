"""Speedtest Tracker API token provisioning."""

from __future__ import annotations

import subprocess

TOKEN_CREATE_TIMEOUT_SECONDS = 20.0

_CREATE_READ_RESULTS_TOKEN = r"""
require '/app/www/vendor/autoload.php';
$app = require '/app/www/bootstrap/app.php';
$app->make(Illuminate\Contracts\Console\Kernel::class)->bootstrap();
$admin = App\Models\User::query()->where('role', 'admin')->first();
if ($admin === null) {
    fwrite(STDERR, 'No admin account found.');
    exit(2);
}
$name = 'Mediabox Homepage Read Results';
$admin->tokens()->where('name', $name)->delete();
$token = $admin->createToken($name, ['results:read'])->plainTextToken;
$separator = strpos($token, '|');
if ($separator === false) {
    fwrite(STDERR, 'Unexpected token format.');
    exit(3);
}
echo substr($token, $separator + 1);
"""  # noqa: S105 — PHP snippet, not a secret literal


def create_read_results_token(container: str, puid: int, pgid: int) -> str:
    """Create a Homepage-only results token in a running Speedtest Tracker container."""
    command = [
        "docker",
        "exec",
        "--user",
        f"{puid}:{pgid}",
        "--workdir",
        "/app/www",
        container,
        "php",
        "-r",
        _CREATE_READ_RESULTS_TOKEN,
    ]
    try:
        proc = subprocess.run(
            command,
            capture_output=True,
            check=False,
            text=True,
            timeout=TOKEN_CREATE_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"token creation timed out in {container}") from exc
    except OSError as exc:
        raise RuntimeError(f"could not run token creation in {container}: {exc}") from exc

    if proc.returncode != 0:
        if "No admin account found." in proc.stderr:
            raise RuntimeError(f"no admin account exists in {container}")
        raise RuntimeError(
            f"token creation failed in {container} (exit status {proc.returncode}); "
            "check the container logs"
        )

    token = proc.stdout.strip()
    if (
        not token
        or len(token) > 256
        or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in token)
    ):
        raise RuntimeError(f"token creation returned invalid output from {container}")
    return token
