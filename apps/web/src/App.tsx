// Areas of the web app, in the order the build plan delivers them.
const AREAS = [
  'Chat',
  'Data console',
  'Assistant builder',
  'Admin console',
  'Governance console',
  'Domain & knowledge studio',
  'Analytics',
  'Live-agent desk',
  'Workflow studio',
];

export function App() {
  return (
    <main style={{ fontFamily: 'system-ui, sans-serif', maxWidth: 640, margin: '48px auto', padding: '0 16px' }}>
      <h1>Eurus</h1>
      <p>Skeleton. No screens are built yet. Planned areas:</p>
      <ul>
        {AREAS.map((area) => (
          <li key={area}>{area}</li>
        ))}
      </ul>
    </main>
  );
}
