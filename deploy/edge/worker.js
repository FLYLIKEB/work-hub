export default {
  async fetch(request) {
    const url = new URL(request.url);
    url.hostname = "coop.gosanun.chamung.com";
    url.pathname = "/work-hub" + url.pathname;
    const upstream = new Request(url, request);
    upstream.headers.delete("Host");
    return fetch(upstream, { redirect: "manual", cache: "no-store" });
  }
};
