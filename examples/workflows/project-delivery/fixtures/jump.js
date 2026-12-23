/* Intentional control. Keyboard and opacity work, but position jumps. */
const guideToggle = document.createElement('button');
guideToggle.type = 'button';
guideToggle.textContent = '导览';
guideToggle.className = 'guide-toggle';
guideToggle.dataset.testid = 'guide-toggle';
guideToggle.setAttribute('aria-controls', 'guide-drawer');
guideToggle.setAttribute('aria-expanded', 'false');

const guideOverlay = document.createElement('div');
guideOverlay.className = 'guide-overlay';
guideOverlay.dataset.open = 'false';
guideOverlay.innerHTML = `<section class="guide-drawer" id="guide-drawer" data-testid="guide-drawer"
  role="dialog" aria-modal="true" aria-labelledby="guide-title" aria-hidden="true" inert>
    <button type="button" class="guide-close" data-testid="guide-close">关闭</button>
    <h2 id="guide-title">田野书架导览</h2>
    <p>从最近的文章开始读起。</p>
    <p>按 Escape 返回书架。</p>
  </section>`;
const guideDrawer = guideOverlay.querySelector('.guide-drawer');
const guideClose = guideDrawer.querySelector('.guide-close');

function setGuide(open) {
  guideOverlay.dataset.open = String(open);
  guideToggle.setAttribute('aria-expanded', String(open));
  guideDrawer.setAttribute('aria-hidden', String(!open));
  guideDrawer.inert = !open;
  (open ? guideClose : guideToggle).focus();
}

guideToggle.addEventListener('click', () => setGuide(true));
guideClose.addEventListener('click', () => setGuide(false));
guideDrawer.addEventListener('keydown', event => {
  if (event.key === 'Escape') setGuide(false);
  if (event.key === 'Tab') event.preventDefault();
});
document.body.append(guideToggle, guideOverlay);
