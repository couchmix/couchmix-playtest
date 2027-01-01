// Section links are ordinary fragment links, including when scripts are disabled.
const nav = document.querySelector('.sections');
const links = [...nav.querySelectorAll('a')];
const sections = links.map(link => document.getElementById(link.hash.slice(1)));
let current;
function trackSection() {
  const top = nav.offsetHeight;
  const atEnd = scrollY + innerHeight >= document.documentElement.scrollHeight - 1;
  let index = 0;
  for (const [i, section] of sections.entries()) {
    const y = section.getBoundingClientRect().top;
    // Several short sections can share the same final scroll position.
    if (atEnd && y >= top - 1 && links[i].hash === location.hash) {
      index = i;
      break;
    }
    if (y <= top + 30 || (atEnd && scrollY > 0)) index = i;
  }
  if (links[index] === current) return;
  current?.removeAttribute('aria-current');
  current = links[index];
  current.setAttribute('aria-current', 'location');
}
window.addEventListener('scroll', trackSection, {passive:true});
window.addEventListener('resize', trackSection);
window.addEventListener('hashchange', trackSection);
trackSection();

// The static gallery doubles as an overview. Keep all original file links and media controls.
for (const panel of document.querySelectorAll('.evidence')) {
  const items = [...panel.querySelectorAll('.media-item, .gallery > a')];
  const pager = panel.querySelector('.pager');
  if (items.length < 2) continue;
  const more = panel.querySelector('.more-screens');
  if (more) {
    panel.querySelector('.gallery').append(...more.querySelectorAll('a'));
    more.remove();
  }
  const [back, next, all] = pager.querySelectorAll('button');
  const count = pager.querySelector('output');
  let index = 0;
  function show(i, overview = false) {
    index = (i + items.length) % items.length;
    panel.classList.toggle('single', !overview);
    items.forEach((item, k) => {
      item.hidden = !overview && k !== index;
      if (item.hidden) item.querySelector('video, audio')?.pause();
    });
    back.hidden = count.hidden = next.hidden = overview;
    count.textContent = (index + 1) + ' / ' + items.length;
    all.textContent = overview ? 'Single view' : 'View all';
    all.setAttribute('aria-expanded', overview);
  }
  back.onclick = () => show(index - 1);
  next.onclick = () => show(index + 1);
  all.onclick = () => show(index, panel.classList.contains('single'));
  pager.hidden = false;
  show(0);
}

const filters = document.querySelector('.filters');
if (filters) {
  const cards = [...document.querySelectorAll('.finding')];
  const selects = [...filters.querySelectorAll('select')];
  function apply() {
    let shown = 0;
    for (const card of cards) {
      card.hidden = selects.some(s => s.value && card.dataset[s.name] !== s.value);
      if (card.hidden) card.querySelectorAll('video, audio').forEach(media => media.pause());
      else shown++;
    }
    filters.querySelector('output').textContent = shown + ' of ' + cards.length + ' findings shown';
  }
  filters.onchange = apply;
  apply();
}
