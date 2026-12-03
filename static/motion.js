const preference = matchMedia('(prefers-reduced-motion: reduce)');
const sections = document.querySelectorAll('[data-scroll-reveal]');

if ('IntersectionObserver' in window && !preference.matches) {
  const observer = new IntersectionObserver(entries => {
    for (const entry of entries) {
      if (!entry.isIntersecting) continue;
      observer.unobserve(entry.target);
      if (!preference.matches && entry.boundingClientRect.top > innerHeight * 0.2) {
        entry.target.classList.add('scroll-arrived');
      }
    }
  }, {threshold: 0, rootMargin: '0px 0px -24px 0px'});

  sections.forEach(section => observer.observe(section));
  preference.addEventListener('change', event => {
    if (event.matches) observer.disconnect();
  });
}
