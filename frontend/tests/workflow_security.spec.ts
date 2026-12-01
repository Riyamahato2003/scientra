import { spawn, type ChildProcess } from "node:child_process";
import { createServer, type Server } from "node:http";
import { once } from "node:events";
import path from "node:path";

import { expect, test } from "@playwright/test";

const workingDirectory = process.cwd();
const frontendDirectory = path.basename(workingDirectory) === "frontend"
  ? workingDirectory
  : path.resolve(workingDirectory, "frontend");
const token = "proxy-security-test-token-not-a-secret";

function firstHeader(value: string | string[] | undefined): string | undefined {
  return Array.isArray(value) ? value[0] : value;
}

async function listen(server: Server): Promise<number> {
  await new Promise<void>((resolve, reject) => {
    server.once("error", reject);
    server.listen(0, "127.0.0.1", () => resolve());
  });
  const address = server.address();
  if (!address || typeof address === "string") throw new Error("Expected a TCP listener.");
  return address.port;
}

async function close(server: Server): Promise<void> {
  if (!server.listening) return;
  await new Promise<void>((resolve, reject) => {
    server.close((error) => error ? reject(error) : resolve());
  });
}

async function availablePort(): Promise<number> {
  const server = createServer();
  const port = await listen(server);
  await close(server);
  return port;
}

function stopNext(child: ChildProcess): void {
  if (!child.pid) return;
  try {
    process.kill(-child.pid, "SIGTERM");
  } catch {
    child.kill("SIGTERM");
  }
}

test("Next local proxy rejects redirects without forwarding its token", async () => {
  test.setTimeout(120_000);
  let sourceToken: string | undefined;
  let sinkToken: string | undefined;
  let sinkPort = 0;

  const sink = createServer((request, response) => {
    sinkToken = firstHeader(request.headers["x-showcase-token"]);
    response.writeHead(200, { "content-type": "application/json" });
    response.end('{"runs":[]}');
  });
  sinkPort = await listen(sink);

  const source = createServer((request, response) => {
    sourceToken = firstHeader(request.headers["x-showcase-token"]);
    response.writeHead(302, {
      location: `http://127.0.0.1:${sinkPort}/capture-token`,
    });
    response.end();
  });
  const sourcePort = await listen(source);
  const nextPort = await availablePort();

  const child = spawn(
    process.execPath,
    [path.join(frontendDirectory, "node_modules/next/dist/bin/next"), "dev", "--webpack", "--hostname", "127.0.0.1", "--port", String(nextPort)],
    {
      cwd: frontendDirectory,
      detached: true,
      env: {
        ...process.env,
        BACKEND_URL: `http://127.0.0.1:${sourcePort}`,
        SCIENTRA_SHOWCASE_TOKEN: token,
        NEXT_TELEMETRY_DISABLED: "1",
      },
      stdio: ["ignore", "pipe", "pipe"],
    },
  );

  let nextOutput = "";
  const childExit = once(child, "exit").then(() => undefined);
  child.stdout?.on("data", (chunk: Buffer) => { nextOutput += chunk.toString(); });
  child.stderr?.on("data", (chunk: Buffer) => { nextOutput += chunk.toString(); });

  try {
    let result: Response | undefined;
    let failure: unknown;
    for (let attempt = 0; attempt < 100; attempt += 1) {
      if (child.exitCode !== null) {
        throw new Error(`Next exited before serving the proxy: ${nextOutput}`);
      }
      try {
        result = await fetch(`http://127.0.0.1:${nextPort}/api/workflow/runs`, {
          redirect: "manual",
        });
        if (result.status === 502) break;
      } catch (error) {
        failure = error;
      }
      await new Promise((resolve) => setTimeout(resolve, 500));
    }

    if (!result) {
      throw new Error(`Next did not serve the route: ${String(failure)}\n${nextOutput}`);
    }
    const responseText = await result.text();
    let body: unknown;
    try {
      body = JSON.parse(responseText) as unknown;
    } catch {
      throw new Error(`Proxy response was not JSON: ${responseText}\n${nextOutput}`);
    }
    expect(result.status).toBe(502);
    expect(body).toEqual({
      error: {
        code: "invalid_workflow_response",
        message: "The local service returned an invalid response.",
      },
    });
    expect(sourceToken).toBe(token);
    expect(sinkToken).toBeUndefined();
  } finally {
    stopNext(child);
    await Promise.race([
      childExit,
      new Promise((resolve) => setTimeout(resolve, 5000)),
    ]);
    await close(source);
    await close(sink);
  }
});
