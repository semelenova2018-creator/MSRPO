// k6 run tests/load.js — use only a disposable local lab instance.
import http from 'k6/http';
import { check, sleep } from 'k6';

const BASE = 'http://127.0.0.1:8080';
export const options = {
  stages: [{duration:'10s',target:5},{duration:'20s',target:15},{duration:'10s',target:0}],
  thresholds: {http_req_failed:['rate<0.01'],http_req_duration:['p(95)<600'],checks:['rate>0.99']},
  insecureSkipTLSVerify: false, maxRedirects: 0
};
function post(path, body, token) {
  const headers = {'Content-Type':'application/json'};
  if (token) headers.Authorization = 'Bearer ' + token;
  return http.post(BASE + path, JSON.stringify(body), {headers,timeout:'5s'});
}
export function setup() {
  const username = 'bench_' + Date.now();
  const response = post('/api/register',{username,password:'lab_' + Math.random().toString(36).slice(2) + '_temporary'});
  if (response.status !== 201) throw Error('Start a local test instance on port 8080');
  const token = response.json('token');
  const channel = post('/api/channels',{name:'Нагрузочный тест ' + Date.now()},token);
  if (channel.status !== 201) throw Error('Could not create the isolated test channel');
  return {token,id:channel.json('id')};
}
export default function ({token,id}) {
  const response = post('/api/channels/' + id + '/messages',{body:'Test message ' + __VU + '/' + __ITER},token);
  check(response,{'message created':res=>res.status===201});
  sleep(.15);
}
export function teardown({token}) { post('/api/logout',{},token); }
