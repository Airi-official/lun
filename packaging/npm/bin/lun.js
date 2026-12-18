#!/usr/bin/env node
"use strict";

const { spawn } = require("node:child_process");

const probeSource =
  "import sys; sys.version_info >= (3, 10) or sys.exit(12); import lun";

function pythonCandidates() {
  if (process.env.LUN_PYTHON) {
    return [[process.env.LUN_PYTHON, []]];
  }
  if (process.platform === "win32") {
    return [
      ["py", ["-3"]],
      ["python", []],
      ["python3", []],
    ];
  }
  return [
    ["python3", []],
    ["python", []],
  ];
}

function canRunLun(command, prefixArgs) {
  return new Promise((resolve) => {
    let child;
    try {
      child = spawn(command, [...prefixArgs, "-c", probeSource], {
        stdio: "ignore",
        windowsHide: true,
      });
    } catch {
      resolve(false);
      return;
    }

    child.once("error", () => resolve(false));
    child.once("exit", (code) => resolve(code === 0));
  });
}

async function findPython() {
  for (const [command, prefixArgs] of pythonCandidates()) {
    if (await canRunLun(command, prefixArgs)) {
      return [command, prefixArgs];
    }
  }
  return null;
}

async function main() {
  const python = await findPython();
  if (!python) {
    const installCommand =
      process.platform === "win32"
        ? "py -3 -m pip install lun-lang"
        : "python3 -m pip install lun-lang";
    process.stderr.write(
      "lun requires Python 3.10+ with the lun-lang runtime installed.\n" +
        `Install it with: ${installCommand}\n` +
        "Set LUN_PYTHON to select a specific Python executable.\n",
    );
    process.exitCode = 127;
    return;
  }

  const [command, prefixArgs] = python;
  const child = spawn(
    command,
    [...prefixArgs, "-m", "lun", ...process.argv.slice(2)],
    {
      stdio: "inherit",
      windowsHide: false,
    },
  );
  child.once("error", (error) => {
    process.stderr.write(`Unable to launch Python runtime: ${error.message}\n`);
    process.exitCode = 1;
  });
  child.once("exit", (code) => {
    process.exitCode = code === null ? 1 : code;
  });
}

main().catch((error) => {
  process.stderr.write(`lun launcher failed: ${error.message}\n`);
  process.exitCode = 1;
});
