const validStatuses = ['in_progress', 'recovered', 'assisted'];

// Feed backend updates through this same transition, using source: 'ai'.
// Assistance must be confirmed by a person or a backend workflow, not inferred from posture.
export function updateIncidentStatus(history, id, status, source = 'manual', updatedAt = new Date().toISOString()) {
  if (!validStatuses.includes(status) || !['manual', 'ai'].includes(source)) return history;
  return history.map(incident => incident.id === id ? {...incident, status, statusSource: source, statusUpdatedAt: updatedAt} : incident);
}
