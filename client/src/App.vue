<script setup>
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue';
import { Capacitor } from '@capacitor/core';
import { IonApp } from '@ionic/vue';

const mobile = Capacitor.isNativePlatform();
const server = ref(localStorage.getItem('msrpo.server') || '');
const base = ref(mobile ? server.value : window.location.origin);
const token = ref(localStorage.getItem('msrpo.token') || '');
const username = ref(''), password = ref(''), profile = ref(null);
const channels = ref([]), selected = ref(null), messages = ref([]);
const error = ref(''), busy = ref(false), posting = ref(false), draft = ref('');
const channelName = ref(''), creating = ref(false), editing = ref(false);
const displayName = ref(''), bio = ref(''), query = ref(''), mode = ref('text');
const results = ref(null), engine = ref(''), list = ref(null), older = ref(true);
const loadingOlder = ref(false), connected = ref(false), sidebar = ref(true);
let ws, retry, refresh, pendingRefresh, activeLoad, refreshAgain = false, channelEpoch = 0, synchronized = null;
const active = computed(() => channels.value.find(c => c.id === selected.value));

function signOutLocal() {
  token.value = ''; localStorage.removeItem('msrpo.token'); profile.value = null;
  channels.value = []; selected.value = null; messages.value = []; sidebar.value = true;
  editing.value = creating.value = false; error.value = ''; draft.value = '';
  stopSocket();
}

async function api(path, options = {}) {
  if (!base.value) throw Error('Укажите адрес сервера');
  const headers = { 'Content-Type': 'application/json' };
  const presented = token.value;
  if (presented) headers.Authorization = 'Bearer ' + presented;
  const response = await fetch(base.value + '/api' + path, { ...options, headers, signal: AbortSignal.timeout(path.startsWith('/search') ? 35000 : 10000) });
  const result = await response.json().catch(() => ({}));
  if (response.status === 401 && presented && presented === token.value) signOutLocal();
  if (!response.ok) throw Error(typeof result.detail === 'string' ? result.detail : 'Ошибка запроса (' + response.status + ')');
  return result;
}

function applyServer() {
  if (!mobile) return;
  const url = new URL(server.value.trim());
  if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password) throw Error('Нужен адрес вида https://chat.example или http://192.168.1.10:8080');
  if (base.value && base.value !== url.origin) signOutLocal();
  base.value = url.origin;
  server.value = url.origin;
  localStorage.setItem('msrpo.server', url.origin);
}

async function authenticate(register) {
  if (busy.value) return;
  error.value = ''; busy.value = true;
  try {
    applyServer();
    const res = await api(register ? '/register' : '/login', {
      method: 'POST', body: JSON.stringify({ username: username.value, password: password.value })
    });
    token.value = res.token; localStorage.setItem('msrpo.token', res.token);
    password.value = ''; await loadAccount();
  } catch (e) { error.value = e.message; }
  finally { busy.value = false; }
}

async function loadAccount() {
  profile.value = await api('/me');
  channels.value = await api('/channels');
  if (!selected.value && channels.value.length) choose(channels.value[0], false);
}

function choose(channel, close = true) {
  if (close) sidebar.value = false;
  selected.value = channel.id;
}

function stopSocket() {
  clearTimeout(retry); clearTimeout(pendingRefresh); clearInterval(refresh);
  const old = ws; ws = null; connected.value = false;
  if (old) { old.onclose = old.onmessage = old.onopen = null; old.close(); }
}

function openSocket(id, epoch) {
  if (!token.value || epoch !== channelEpoch) return;
  const url = new URL(base.value + '/api/ws/' + id);
  url.protocol = url.protocol === 'https:' ? 'wss:' : 'ws:';
  const socket = new WebSocket(url);
  ws = socket;
  socket.onopen = () => socket.send(token.value);
  socket.onmessage = e => {
    const data = JSON.parse(e.data);
    if (data.type === 'ready') connected.value = true;
    if (data.type !== 'ping' && !pendingRefresh) pendingRefresh = setTimeout(() => {
      pendingRefresh = null; reconcile(epoch);
    }, 60);
  };
  socket.onclose = () => {
    if (ws !== socket) return;
    connected.value = false;
    retry = setTimeout(() => openSocket(id, epoch), 1800);
  };
}

function merge(incoming, keepPosition = false) {
  const box = list.value;
  const nearBottom = box && box.scrollHeight - box.clientHeight - box.scrollTop < 140;
  const merged = new Map(messages.value.map(m => [m.id, m]));
  incoming.forEach(m => merged.set(m.id, m));
  messages.value = [...merged.values()].sort((a,b) => a.id - b.id);
  if (!keepPosition && (!box || nearBottom || !box.scrollTop && messages.value.length === incoming.length)) {
    nextTick(() => { if (list.value) list.value.scrollTop = list.value.scrollHeight; });
  }
}

async function reconcile(epoch = channelEpoch) {
  if (epoch !== channelEpoch || !selected.value || !token.value) return;
  if (activeLoad?.epoch === epoch) { refreshAgain = true; return; }
  const id = selected.value, job = {epoch}; activeLoad = job;
  try {
    const cursor = synchronized;
    const latest = await api('/channels/' + id + '/messages?limit=100' + (cursor === null ? '' : '&after=' + cursor));
    if (epoch !== channelEpoch) return;
    if (cursor === null) older.value = latest.length === 100;
    synchronized = latest.at(-1)?.id ?? cursor ?? 0;
    merge(latest);
    if (cursor !== null && latest.length === 100) refreshAgain = true;
  } catch (e) { if (epoch === channelEpoch && token.value) error.value = e.message; }
  finally {
    if (activeLoad === job) {
      activeLoad = null;
      if (refreshAgain) { refreshAgain = false; reconcile(epoch); }
    }
  }
}

watch(selected, id => {
  const epoch = ++channelEpoch;
  stopSocket(); pendingRefresh = null; refreshAgain = false;
  synchronized = null; messages.value = []; results.value = null; query.value = ''; older.value = true;
  if (id && token.value) {
    reconcile(epoch); openSocket(id, epoch);
    refresh = setInterval(async () => {
      reconcile(epoch);
      try {
        const updated = await api('/channels');
        if (epoch === channelEpoch) channels.value = updated;
      } catch { /* History polling shows connection failures. */ }
    }, 10000);
  }
});

async function loadOlder() {
  if (!messages.value.length || loadingOlder.value) return;
  const epoch = channelEpoch, before = messages.value[0].id;
  const oldHeight = list.value?.scrollHeight, oldTop = list.value?.scrollTop;
  loadingOlder.value = true;
  try {
    const batch = await api('/channels/' + selected.value + '/messages?before=' + before);
    if (epoch !== channelEpoch) return;
    older.value = batch.length === 50; merge(batch, true);
    await nextTick();
    if (list.value && oldHeight !== undefined) list.value.scrollTop = oldTop + list.value.scrollHeight - oldHeight;
  } catch (e) { error.value = e.message; }
  finally { loadingOlder.value = false; }
}

async function send() {
  const body = draft.value.trim(), id = selected.value;
  if (!body || !id || posting.value) return;
  const epoch = channelEpoch; posting.value = true; error.value = '';
  try {
    const message = await api('/channels/' + id + '/messages', { method:'POST', body:JSON.stringify({body}) });
    if (epoch === channelEpoch) {
      if (draft.value.trim() === body) draft.value = '';
      merge([message]); await nextTick();
      if (list.value) list.value.scrollTop = list.value.scrollHeight;
    }
  } catch(e) { error.value = e.message; }
  finally { posting.value = false; }
}

async function createChannel() {
  if (!channelName.value.trim() || busy.value) return;
  busy.value = true;
  try {
    const c = await api('/channels', { method:'POST', body:JSON.stringify({name:channelName.value}) });
    channels.value = await api('/channels'); creating.value = false; channelName.value = ''; choose(c);
  } catch(e) { error.value = e.message; }
  finally { busy.value = false; }
}

function editProfile() {
  displayName.value = profile.value.display_name; bio.value = profile.value.bio; editing.value = true;
}

async function saveProfile() {
  if (busy.value) return;
  busy.value = true;
  try {
    profile.value = await api('/me', { method:'PATCH', body:JSON.stringify({display_name:displayName.value,bio:bio.value}) });
    editing.value = false; reconcile();
  } catch(e) { error.value = e.message; }
  finally { busy.value = false; }
}

async function search() {
  if (!query.value.trim() || !selected.value || busy.value) return;
  const epoch = channelEpoch;
  busy.value = true; error.value = '';
  try {
    const res = await api('/search?' + new URLSearchParams({ q:query.value, channel_id:selected.value, mode:mode.value }));
    if (epoch === channelEpoch) { results.value = res.items; engine.value = res.engine; }
  } catch(e) { error.value = e.message; }
  finally { busy.value = false; }
}

async function logout() {
  try { await api('/logout',{method:'POST'}); } catch { /* local sign-out remains possible offline */ }
  signOutLocal();
}

function clock(value) {
  return new Intl.DateTimeFormat('ru', { day:'numeric', month:'short', hour:'2-digit', minute:'2-digit' }).format(new Date(value));
}
function initial(name) { return name?.trim().charAt(0).toUpperCase() || '#'; }

onMounted(async () => {
  if (token.value && base.value) {
    try { await loadAccount(); }
    catch (e) { error.value = e.message; }
  }
});
onUnmounted(stopSocket);
</script>

<template>
  <IonApp>
  <main class="shell">
    <section v-if="!profile" class="welcome">
      <div class="brand"><span class="logo">M</span><span>MSRPO<span class="brand-sub">Учебный чат</span></span></div>
      <h1>Всё общение.<br>В одном чате.</h1>
      <p class="muted">Общие каналы, история и поиск на любом устройстве.</p>
      <form class="stack" @submit.prevent="authenticate(false)">
        <label v-if="mobile">Адрес сервера<input v-model="server" type="url" required placeholder="http://192.168.1.10:8080"></label>
        <label>Логин<input v-model="username" required pattern="[A-Za-z0-9_]{3,30}" autocomplete="username" placeholder="Например, maxim"></label>
        <label>Пароль<input v-model="password" type="password" required minlength="8" maxlength="128" autocomplete="current-password" placeholder="От 8 символов"></label>
        <div class="actions"><button :disabled="busy">Войти</button><button type="button" class="secondary" :disabled="busy" @click="authenticate(true)">Регистрация</button></div>
      </form>
      <p v-if="error" class="error" role="alert">{{ error }}</p>
    </section>
    <template v-else>
      <aside class="sidebar" :class="{ 'mobile-visible':sidebar }">
        <div class="brand"><span class="logo">M</span><span>MSRPO<span class="brand-sub">Учебный чат</span></span></div>
        <div class="sidehead"><span>КАНАЛЫ</span><button class="icon" aria-label="Добавить канал" @click="creating = !creating">+</button></div>
        <form v-if="creating" class="channel-form" @submit.prevent="createChannel"><input v-model="channelName" maxlength="60" required placeholder="Название"><button :disabled="busy">Создать</button></form>
        <nav aria-label="Каналы">
          <button v-for="c in channels" :key="c.id" class="channel" :class="{ chosen:c.id===selected }" @click="choose(c)"><span>#</span>{{ c.name }}</button>
        </nav>
        <footer class="identity"><button class="profile-button" @click="editProfile"><span class="avatar">{{ initial(profile.display_name) }}</span><span>{{ profile.display_name }}<small>{{ '@' + profile.username }}</small></span></button><button class="icon secondary" aria-label="Выйти" @click="logout">↗</button></footer>
      </aside>
      <section v-if="active" class="chat" :class="{ 'mobile-hidden':sidebar }">
        <header class="top">
          <button class="icon mobile-back" aria-label="К каналам" @click="sidebar=true">‹</button>
          <div class="title"><strong># {{ active.name }}</strong><small><span class="status" :class="{ online:connected }"></span>{{ connected ? 'В сети' : 'Подключение…' }}</small></div>
        </header>
        <form class="search" @submit.prevent="search">
          <input v-model="query" maxlength="300" aria-label="Поиск по каналу" placeholder="Поиск по каналу">
          <select v-model="mode" aria-label="Режим поиска"><option value="text">По словам</option><option value="semantic">По смыслу</option></select>
          <button class="secondary" :disabled="busy">Найти</button>
          <button v-if="results" class="icon" type="button" aria-label="Закрыть результаты" @click="results=null">×</button>
        </form>
        <div v-if="error" class="error banner" role="alert">{{ error }} <button class="icon" @click="error=''">×</button></div>
        <div ref="list" class="timeline" aria-label="Сообщения">
          <div v-if="results" class="muted summary">Найдено: {{ results.length }} · {{ engine }}</div>
          <button v-else-if="older && messages.length" class="secondary earlier" :disabled="loadingOlder" @click="loadOlder">Ранние сообщения</button>
          <p v-if="!(results || messages).length" class="muted empty">{{ results ? 'Совпадений нет' : 'Сообщений пока нет. Напишите первым!' }}</p>
          <article v-for="m in (results || messages)" :key="m.id" class="message" :class="{ mine:m.user_id===profile.id }">
            <div class="avatar">{{ initial(m.display_name) }}</div>
            <div class="bubble"><header><strong>{{ m.display_name }}</strong><time :datetime="m.created_at">{{ clock(m.created_at) }}</time></header><p>{{ m.body }}</p></div>
          </article>
        </div>
        <form class="composer" @submit.prevent="send">
          <textarea v-model="draft" maxlength="4000" rows="2" placeholder="Написать сообщение…" aria-label="Текст сообщения" @keydown.enter.exact.prevent="send"></textarea>
          <button :disabled="posting || !draft.trim()">Отправить</button>
        </form>
      </section>
      <div v-if="editing" class="modal" @click.self="editing=false">
        <form class="stack dialog" aria-label="Профиль" @submit.prevent="saveProfile">
          <h2>Профиль</h2>
          <label>Имя<input v-model="displayName" maxlength="60" required></label>
          <label>О себе<textarea v-model="bio" maxlength="300" rows="3"></textarea></label>
          <p v-if="error" class="error">{{ error }}</p>
          <div class="actions"><button :disabled="busy">Сохранить</button><button type="button" class="secondary" @click="editing=false">Закрыть</button></div>
        </form>
      </div>
    </template>
  </main>
  </IonApp>
</template>
