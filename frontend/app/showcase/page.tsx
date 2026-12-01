import Showcase from "./workspace";

export const dynamic = "force-dynamic";

export default async function Page() {
  let data = null;
  const token = process.env.SCIENTRA_SHOWCASE_TOKEN;
  if (token) {
    try {
      const response = await fetch((process.env.BACKEND_URL ?? "http://localhost:8000") + "/v1/showcase/run", {
        headers: { "X-Showcase-Token": token },
        cache: "no-store",
        signal: AbortSignal.timeout(5000),
      });
      if (response.ok) data = await response.json();
    } catch {
      // Never expose secrets, internal paths, or backend diagnostics in the page.
    }
  }
  return <Showcase data={data} />;
}
