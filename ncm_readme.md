The path now runs end to end, uncompiled: 

load ```usb_ncm_http_ipv4_all.fs, init-static-ipv4, start-http-server``` 

then http://192.168.137.2/time from the host.

Nothing has touched silicon. 
When you load it, ```ncm-status``` and ```usb-ncm-frame-status``` are the instruments — ```ncm-link-up?``` tells you whether the host attached its driver at all, which is the first thing to confirm. 

If you want the telnet REPL as well, ```pico_w_repl_ipv4.fs``` is a mechanical port: two import lines and the ```pico-w-net::``` prefix.
