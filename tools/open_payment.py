"""Opens the page of a payment or table QR code that was just copied as a screenshot. Run by open-payment.cmd."""

import sys
import webbrowser

import cv2
import numpy
from PIL import Image, ImageGrab

# Only our own pages, whatever else a QR code may say.
SITES = ("http://localhost:5170", "https://kosh-live.vercel.app")
OURS = tuple(f"{site}{page}" for site in SITES for page in ("/api/pay/", "/guest/#/t/"))

picture = ImageGrab.grabclipboard()
if not isinstance(picture, Image.Image):
    sys.exit("There is no screenshot. Press Windows + Shift + S, select the QR code, and open this file again.")
link = cv2.QRCodeDetector().detectAndDecode(cv2.cvtColor(numpy.array(picture.convert("RGB")), cv2.COLOR_RGB2BGR))[0]
if link.startswith("upi://"):
    sys.exit("This QR code is from the sample version. Use http://localhost:5170/counter/ instead.")
if not link.startswith(OURS):
    sys.exit("This is not a Kosh code. Select the whole QR code, with a little white around it.")
webbrowser.open(link)
