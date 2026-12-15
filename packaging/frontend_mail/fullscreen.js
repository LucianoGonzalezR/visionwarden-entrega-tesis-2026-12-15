// The desktop bridge controls the native frame; browsers use the Fullscreen API.
export async function fullscreenState(win = window, doc = document) {
  const bridge = win.pywebview?.api;
  if (bridge?.get_window_state) return Boolean((await bridge.get_window_state()).fullscreen);
  return Boolean(doc.fullscreenElement);
}

export async function setFullscreen(enabled, win = window, doc = document) {
  const bridge = win.pywebview?.api;
  if (bridge?.set_fullscreen) return Boolean((await bridge.set_fullscreen(enabled)).fullscreen);
  if (enabled && !doc.fullscreenElement) await doc.documentElement.requestFullscreen();
  if (!enabled && doc.fullscreenElement) await doc.exitFullscreen();
  return Boolean(doc.fullscreenElement);
}

export async function toggleFullscreen(win = window, doc = document) {
  return setFullscreen(!await fullscreenState(win, doc), win, doc);
}
