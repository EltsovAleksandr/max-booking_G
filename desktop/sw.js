// Only static shell files. Fetch all business data and credentials directly.
const shell = 'booking-desktop-v2';
const files = ['./','style.css','app.js','team.js','icon.svg','app.webmanifest']
  .map(path => new URL(path, self.registration.scope).href);
self.addEventListener('install', e => e.waitUntil(caches.open(shell).then(c => c.addAll(files))));
self.addEventListener('fetch', e => {
  if (e.request.method === 'GET' && files.includes(e.request.url)) {
    e.respondWith(fetch(e.request).catch(() => caches.match(e.request)));
  }
});
