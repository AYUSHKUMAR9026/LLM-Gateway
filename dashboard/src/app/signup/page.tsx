import Link from "next/link";
import { CustomerAuthForm } from "@/components/customer-auth-form";

export default function Signup() {
  return <main className="login"><section className="panel stack">
    <p className="brand">LLM Gateway</p><h1>Create your workspace</h1>
    <CustomerAuthForm action="register" />
    <Link href="/customer-login">Already registered? Sign in</Link>
  </section></main>;
}
