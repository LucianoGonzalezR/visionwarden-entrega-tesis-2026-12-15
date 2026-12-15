export default function StatusCard({ icon: Icon, label, value, tone = 'green' }) {
  return <div className={`status-card ${tone}`}><Icon size={18} strokeWidth={1.8} /><div><span className="eyebrow">{label}</span><strong>{value}</strong></div></div>;
}
