/* api.js — fetch wrapper around the FastAPI backend (same origin, base '').
   Exposes window.DCR.api = { get, post, postForm, del, upload }.
   On !ok throws Error whose message is the server's {detail}. */
(function () {
  'use strict';

  const base = '';

  async function parseResponse(res) {
    let data = null;
    const ct = res.headers.get('content-type') || '';
    if (ct.includes('json')) {
      data = await res.json();
    } else {
      const text = await res.text();
      try { data = JSON.parse(text); } catch (e) { data = text ? { detail: text } : null; }
    }
    if (!res.ok) {
      let msg = 'HTTP ' + res.status + ' ' + res.statusText;
      if (data && data.detail !== undefined) {
        msg = typeof data.detail === 'string' ? data.detail : JSON.stringify(data.detail);
      }
      const err = new Error(msg);
      err.status = res.status;
      err.data = data;
      throw err;
    }
    return data;
  }

  async function request(method, path, body) {
    const init = { method, headers: {} };
    if (body instanceof FormData) {
      init.body = body; // browser sets the multipart boundary itself
    } else if (body !== undefined && body !== null) {
      init.headers['Content-Type'] = 'application/json';
      init.body = JSON.stringify(body);
    }
    let res;
    try {
      res = await fetch(base + path, init);
    } catch (e) {
      throw new Error('Network error: ' + e.message);
    }
    return parseResponse(res);
  }

  window.DCR = window.DCR || {};
  window.DCR.api = {
    base,
    get: (path) => request('GET', path),
    post: (path, body) => request('POST', path, body),
    postForm: (path, formData) => request('POST', path, formData),
    del: (path) => request('DELETE', path),
    /* POST /api/jobs/upload — multipart fields: file (required), name (optional). */
    upload(file, name) {
      const fd = new FormData();
      fd.append('file', file);
      if (name) fd.append('name', name);
      return request('POST', '/api/jobs/upload', fd);
    },
  };
})();
