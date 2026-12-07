document.querySelector('form').addEventListener('submit', event => {
  event.preventDefault();
  window.location.assign('msrpo-config://connect?server=' + encodeURIComponent(document.getElementById('server').value));
});
