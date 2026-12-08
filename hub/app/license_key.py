"""Vendor public key used to verify CANE-IT licenses (perpetual, offline license files).

PRODUCTION key of CANE-IT, created in «Emisor de licencias CANE-IT» (vendor/emisor-licencias.html) and set in
0.8.2. Only the PUBLIC key lives here; the private key never leaves the vendor's .caneitkey file. The customer
cannot change this value: it is compiled into the installer on purpose. Licenses signed with the 0.8.0 test
key (llave-pruebas.caneitkey) are no longer accepted.
"""
VENDOR_PUBLIC_KEY_B64 = "fYjWjfEMI6xqOv0C9YtOKHIobVqAAjaj9Nkx1M/EQYs="
