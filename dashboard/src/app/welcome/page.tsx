import Link from "next/link";

export default function Welcome() {
  const url = (process.env.GATEWAY_PUBLIC_URL ?? "http://localhost:8000").replace(/\/$/, "") + "/v1";
  return <main className="workspace stack mx-auto">
    <header className="actions"><span className="brand">LLM Gateway</span>
      <Link className="button secondary" href="/customer-login">Sign in</Link>
      <Link className="button" href="/signup">Create workspace</Link></header>
    <section className="panel stack py-12"><h1>One gateway for your AI providers</h1>
      <p>Connect your own Gemini, Groq, and OpenAI accounts. Use a single OpenAI-compatible API to manage model selection, caching, routing and reliability.</p>
      <div className="actions"><Link className="button" href="/signup">Get started</Link><Link href="https://github.com/AYUSHKUMAR9026/LLM-Gateway">GitHub repository</Link></div>
    </section>
    <div className="grid-three">
      <section className="panel stack"><h2>Bring your own keys</h2><p>Your workspace stores encrypted provider credentials. Your provider account receives its own charges.</p></section>
      <section className="panel stack"><h2>Optimize requests</h2><p>Enable exact caching, rule-based routing and eligible fallback models to control request behavior.</p></section>
      <section className="panel stack"><h2>Track usage</h2><p>View token consumption, accounted costs and estimated savings for your workspace.</p></section>
    </div>
    <section className="panel stack"><h2>How it works</h2><ol className="detail-list"><li>Create your isolated workspace.</li><li>Connect and verify your provider keys.</li><li>Select models and create a gateway API key.</li><li>Use the gateway from the playground or your applications.</li></ol>
      <Link href="https://github.com/AYUSHKUMAR9026/LLM-Gateway/tree/main/docs">Documentation</Link>
    </section>
    <section className="panel stack"><h2>Developer integration</h2><pre>{`import os
from openai import OpenAI
client = OpenAI(base_url="${url}", api_key=os.environ["GATEWAY_API_KEY"])
response = client.chat.completions.create(
    model="auto",  # Enable automatic routing first
    messages=[{"role": "user", "content": "Hello"}]
)`}</pre></section>
  </main>;
}
