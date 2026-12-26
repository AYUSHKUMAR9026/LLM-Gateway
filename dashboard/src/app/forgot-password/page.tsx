import { CustomerAuthForm } from "@/components/customer-auth-form";

export default function ForgotPassword() {
  return <main className="login"><section className="panel stack">
    <p className="brand">LLM Gateway</p><h1>Reset your password</h1>
    <CustomerAuthForm action="forgot-password" />
  </section></main>;
}
