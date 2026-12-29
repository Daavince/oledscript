import time
import math
import subprocess
import digitalio
import board
from PIL import Image, ImageDraw, ImageFont
import adafruit_rgb_display.ssd1351 as ssd1351  # pylint: disable=unused-import
import configparser
from pathlib import Path
import socket
from io import BytesIO

STATIC_PINOC = Path("/home/pi/oledscript/PINOC.gif")
REMOTE_PINOC = Path("/dev/shm/PINOC.gif")
OLED_GIF = Path("/dev/shm/oledstatuspi.gif")
SYNC_LOCAL = Path("/home/pi") / ("rpi-config-" + socket.gethostname().split(".")[0].lower()) / "sync.local.conf"


REMOTE_PINOC_COUNTDOWN = Path("/dev/shm/remotepinoccountdown")
previous_countdown = None


def temporary_live_active():
    global previous_countdown
    try:
        countdown = max(0, int(REMOTE_PINOC_COUNTDOWN.read_text().strip()))
    except (OSError, ValueError):
        countdown = 0
    active = countdown > 0 and previous_countdown is not None and countdown != previous_countdown
    previous_countdown = countdown
    return active


def remote_pinoc_mode():
    try:
        settings = configparser.ConfigParser(interpolation=None, inline_comment_prefixes=("#",))
        settings.read(SYNC_LOCAL)
        mode = settings.get("remote-pinoc", "remote-PINOC", fallback="unavailable").strip().lower()
        temporary_live = temporary_live_active()
        if mode not in ("dormant", "live"):
            return "unavailable"
        return "live" if temporary_live else mode
    except (OSError, configparser.Error, ValueError):
        return "unavailable"


def atomic_gif_write(target, content):
    temporary = target.with_name(target.name + ".tmp")
    temporary.write_bytes(content)
    temporary.replace(target)


last_remote_mode = None


def publish_remote_pinoc(content=None):
    global last_remote_mode
    mode = remote_pinoc_mode()
    try:
        if mode == "live" and content is not None:
            atomic_gif_write(REMOTE_PINOC, content)
        elif mode == "dormant" or mode == "live":
            if mode != last_remote_mode or not REMOTE_PINOC.exists() or content is None:
                atomic_gif_write(REMOTE_PINOC, STATIC_PINOC.read_bytes())
        else:
            REMOTE_PINOC.unlink(missing_ok=True)
        if mode != last_remote_mode:
            print(f"Remote PINOC mode: {mode}", flush=True)
        last_remote_mode = mode
    except OSError as exc:
        last_remote_mode = None
        try:
            REMOTE_PINOC.unlink(missing_ok=True)
        except OSError:
            pass
        print(f"Remote PINOC update failed: {exc}", flush=True)


# Read file with user defined settings
config = configparser.ConfigParser()
config.read(['/home/pi/oledscript/oledstatuspi.conf', '/home/pi/oledscript/oledstatuspi.local.conf'])
# Get name of the system from user settings
SysName = config['general']['SysName']
# Get rotation orientation of display
DisplayRotation = int(config['general']['DisplayRotation'])
# Get display font
FontLocation = config['general']['FontLocation']
FontSize = int(config['general']['FontSize'])

# Get performance variables from user settings (high refresh rates impact CPU usage significantly)
RefreshTime = float(config['performance']['RefreshTime'])
LoopsBeforeRefreshMedium = int(config['performance']['LoopsBeforeRefreshMedium'])
LoopsBeforeRefreshLow = int(config['performance']['LoopsBeforeRefreshLow'])
# Get configuration of status items
LINE01 = config['statusselection']['LINE01'].split(",")
LINE02 = config['statusselection']['LINE02'].split(",")
LINE03 = config['statusselection']['LINE03'].split(",")
LINE04 = config['statusselection']['LINE04'].split(",")
LINE05 = config['statusselection']['LINE05'].split(",")
LINE06 = config['statusselection']['LINE06'].split(",")
LINE07 = config['statusselection']['LINE07'].split(",")
LINE08 = config['statusselection']['LINE08'].split(",")
LINE09 = config['statusselection']['LINE09'].split(",")
LINE10 = config['statusselection']['LINE10'].split(",")
LINES = [LINE01, LINE02, LINE03, LINE04, LINE05, LINE06, LINE07, LINE08, LINE09, LINE10]

# SSD1351 framebuffer dimensions are independent of physical display availability.
BAUDRATE = 24000000
width, height = (128, 128)
disp = None
last_display_retry = 0.0
cs_pin = dc_pin = reset_pin = None

def release_display():
    global disp, cs_pin, dc_pin, reset_pin
    disp = None
    for pin in (reset_pin, dc_pin, cs_pin):
        if pin is not None:
            try:
                pin.deinit()
            except (OSError, RuntimeError, ValueError):
                pass
    cs_pin = dc_pin = reset_pin = None

def initialize_display():
    global disp, last_display_retry, cs_pin, dc_pin, reset_pin
    last_display_retry = time.monotonic()
    release_display()
    try:
        cs_pin = digitalio.DigitalInOut(board.CE0)
        dc_pin = digitalio.DigitalInOut(board.D24)
        reset_pin = digitalio.DigitalInOut(board.D25)
        spi = board.SPI()
        disp = ssd1351.SSD1351(spi, rotation=DisplayRotation, cs=cs_pin, dc=dc_pin, rst=reset_pin, baudrate=BAUDRATE)
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"OLED initialization failed: {exc}", flush=True)
        release_display()

initialize_display()
def update_display(frame):
    global disp
    if disp is None and time.monotonic() - last_display_retry >= 30:
        initialize_display()
    if disp is not None:
        try:
            disp.image(frame)
        except (OSError, RuntimeError, ValueError) as exc:
            print(f"OLED update failed: {exc}", flush=True)
            release_display()

# Create the RGB framebuffer even if no OLED is attached.
image = Image.new("RGB", (width, height))
# Get drawing object to draw on image.
draw = ImageDraw.Draw(image)

# Pillow/FreeType on Buster rendered VCR OSD Mono 11px with an exact
# 6-pixel character advance. Preserve that layout on Bookworm.

_original_draw_text = draw.text
def draw_text_buster(xy, text, font=None, fill=None, **kwargs):
    x, y = xy
    for char in str(text):
        _original_draw_text((x, y), char, font=font, fill=fill, **kwargs)
        x += 6

# Draw a black filled box to clear the image.
draw.rectangle((0, 0, width, height), outline="#000000", fill="#000000")
# Display PINOC startup screen for 10 seconds.
publish_remote_pinoc()
try:
    startup_image = Image.open("/home/pi/oledscript/PINOC.gif").convert("RGB")
    update_display(startup_image)
    atomic_gif_write(OLED_GIF, STATIC_PINOC.read_bytes())
    time.sleep(10)
except (OSError, ValueError) as exc:
    print(f"PINOC startup screen failed: {exc}", flush=True)
    update_display(image)

# Load a TTF font.
# Some other nice fonts to try: http://www.dafont.com/bitmap.php
#font1 = ImageFont.truetype("/usr/share/fonts/truetype/VCR_OSD_MONO_1.001.ttf", 11)
font1 = ImageFont.truetype(FontLocation, FontSize)
# First define some constants to allow easy positioning of text.
padding = -2
indent = 1
line_height = font1.getbbox("Test")[3]
spacing = line_height
x = 0
y = 0

# Prepare configuration for evaluation and drawing (expand the split lines)
numinserts = 0
for j in range(len(LINES)):
     if len(LINES[j+numinserts]) > 4 and LINES[j+numinserts][1] != "SPLIT":
          if LINES[j+numinserts][4] == "SPLIT":
               LINES.insert(j+1+numinserts, LINES[j+numinserts][5:])
               LINES[j+numinserts] = LINES[j+numinserts][0:4]
               LINES[j+numinserts] = ['S', 0, 0] + LINES[j+numinserts]
               LINES[j+1+numinserts] = ['S', -spacing, 66] + LINES[j+1+numinserts]
               numinserts += 1
          else:
               LINES[j+numinserts] = ['F', 0, 0] + LINES[j+numinserts]
     elif len(LINES[j+numinserts]) > 2:
          if LINES[j+numinserts][1] == "SPLIT":
               LINES.insert(j+1+numinserts, LINES[j+numinserts][2:])
               LINES[j+numinserts] = LINES[j+numinserts][0:1]
               LINES[j+numinserts] = ['S', 0, 0] + LINES[j+numinserts]
               LINES[j+1+numinserts] = ['S', -spacing, 66] + LINES[j+1+numinserts]
               numinserts += 1
          else:
               LINES[j+numinserts] = ['F', 0, 0] + LINES[j+numinserts]
     else:
          LINES[j+numinserts] = ['F', 0, 0] + LINES[j+numinserts]

#for j in range(len(LINES)):
#     print (LINES[j])

# Set a initial value for a few variables
SysUpLastPowerIssue = 0
ConnectionLastDown = 0
TimeDenom = 1
MediumRefreshCount = 1 #LoopsBeforeRefreshMedium
LowRefreshCount = 1 #LoopsBeforeRefreshLow
FirstRun = True
activity_step = 1

# First, some checks are only one-off and need not to be checked repeatedly
# OS version (one-off as cannot change without reboot)
cmd = "cat /etc/os-release | grep CODENAME | sed -e 's/VERSION_CODENAME=//' -e 's/[a-z]/\\U&/g' | tr -d '\\n'"
SysOSversion = subprocess.check_output(cmd, shell=True).decode("utf-8")
# CPU usage: time-weighted exponential moving average (15 seconds)
cpu_previous = None
cpu_ema = None


def CpuUsage():
    global cpu_previous, cpu_ema
    try:
        with open("/proc/stat") as f:
            ticks = tuple(map(int, f.readline().split()[1:9]))
        if len(ticks) != 8:
            raise ValueError("Invalid CPU counters")
    except (OSError, ValueError):
        return "--" if cpu_ema is None else f"{cpu_ema:.0f}"
    now = time.monotonic()
    previous = cpu_previous
    cpu_previous = (now, ticks)
    if previous is not None:
        elapsed = now - previous[0]
        delta = [current - before for current, before in zip(ticks, previous[1])]
        total = sum(delta)
        if elapsed > 0 and total > 0 and min(delta) >= 0:
            usage = 100.0 * (total - delta[3] - delta[4]) / total
            alpha = 1.0 - math.exp(-elapsed / 15.0)
            cpu_ema = usage if cpu_ema is None else cpu_ema + alpha * (usage - cpu_ema)
    return "--" if cpu_ema is None else f"{cpu_ema:.0f}"

def ServiceStatus(Service, Type):
     if Type == "SystemCtl" and Service.endswith(".timer"):
          try:
               properties = subprocess.check_output(["systemctl", "show", Service, "-p", "ActiveState", "-p", "SubState", "-p", "ActiveEnterTimestampMonotonic"], text=True)
               values = dict(line.split("=", 1) for line in properties.splitlines() if "=" in line)
               if values.get("ActiveState") == "failed":
                    return "ERx", ""
               if values.get("ActiveState") != "active":
                    return "NOx", ""
               if values.get("SubState") not in ("waiting", "running"):
                    return "??x", ""
               started = int(values.get("ActiveEnterTimestampMonotonic", "0"))
               uptimeS = max(0, int(float(__import__("pathlib").Path("/proc/uptime").read_text().split()[0]) - started / 1000000)) if started > 0 else 0
               uptime = str(round(int(float(uptimeS)) / TimeDenom)) if started > 0 else ""
               return "OKx", uptime
          except (OSError, ValueError, subprocess.CalledProcessError):
               return "??x", ""
     if Type == "SystemCtl" and Service.endswith(".service"):
          try:
               properties = subprocess.check_output(["systemctl", "show", Service, "-p", "Type", "-p", "ActiveState", "-p", "Result", "-p", "ExecMainStatus", "-p", "ExecMainExitTimestampMonotonic"], text=True)
               values = dict(line.split("=", 1) for line in properties.splitlines() if "=" in line)
               if values.get("Type") == "oneshot":
                    state = values.get("ActiveState")
                    if state == "failed": return "ERx", ""
                    if state == "activating": return "OKx", ""
                    if state == "inactive" and values.get("Result") == "success" and values.get("ExecMainStatus") == "0" and int(values.get("ExecMainExitTimestampMonotonic", "0")) > 0:
                         finished = int(values["ExecMainExitTimestampMonotonic"])
                         uptimeS = max(0, int(float(__import__("pathlib").Path("/proc/uptime").read_text().split()[0]) - finished / 1000000))
                         uptime = str(round(int(float(uptimeS)) / TimeDenom))
                         return "OKx", uptime
                    return "NOx", ""
          except (OSError, ValueError, subprocess.CalledProcessError):
               return "??x", ""
     if Type == "SystemCtl":
          Before = "systemctl status"
          After = ""
     else:
          Before = "service"
          After = " status"
     #cmd1 = "{} {}{} | head -n 6 | grep \"active (running)\" -c | sed 's/1/\'OKx\'/; s/0/\'NOx\'/'".format(Before, Service, After)
     cmd1 = "{} {}{} | head -n 6 | sed -n -e 's/^.*Active: //p' | sed 's/failed/ERx/;s/inactive/NOx/;s/active (running)/OKx/;s/active (exited)/ERx/'".format(Before, Service, After)
     #print (cmd1)
     try:
          status = subprocess.check_output(cmd1, shell=True).decode("utf-8")[0:3]
     except subprocess.CalledProcessError as e:
          status = "--x"
     if len(status) == 0:
          status = "??x"
     #print (status)
     if status[0:2] == "OK":
          #cmd0 = "{} {}{} | grep 'Main PID' -m 1".format(Before, Service, After)
          #out = subprocess.check_output(cmd0, shell=True).decode("utf-8")
          #print ("start")
          #print (out)
          #print ("stop")
          cmd2a = "{} {}{} | grep 'Main PID' -m 1 | awk {}".format(Before, Service, After, "'{printf \"%0.f\", $3}'")
          cmd2b = "{} {}{} | grep -E '(├─|└─)' -m 1 | sed 's/─/ /' | awk {}".format(Before, Service, After, "'{printf \"%0.f\", $2}'")
          process = subprocess.check_output(cmd2a, shell=True).decode("utf-8")
          if len(process) < 1: # in this case, Main PID does not exist and running process needs to be identified from tree with cmd2b
               process = subprocess.check_output(cmd2b, shell=True).decode("utf-8")
          #print (len(process))
          cmd3 = "ps -p {} -o etimes= | awk {}".format(process, "'{printf \"%0.f\\n\", $1}'")
          uptimeS = subprocess.check_output(cmd3, shell=True).decode("utf-8")
          try:
               uptime = str(round(int(float(uptimeS)) / TimeDenom))
          except:
               uptime = ""
               print ("start:")
               print (cmd2a)
               print (cmd2b)
               print (process)
               print (cmd3)
               print (uptimeS)
     else:
          uptime = ""
     return status, uptime

def DriveStatus(Drive):
     cmd1 = "df | grep {} -c | sed 's/[1-9]/'OKx'/; s/[1-9][1-9]/'OKx'/; s/0/'NOx'/'".format(Drive)
     drivestatus = subprocess.check_output(cmd1, shell=True).decode("utf-8")
     if drivestatus[0:2] == "OK":
          cmd2 = "df | grep {} | awk {}".format(Drive, "'{sumU += $3; sumA +=$4} END {printf \"%.1f, %.0f\" , (sumU + sumA)/1024/1024/1024 , sumU/(sumU + sumA)*100}'")
          #print (cmd2)
          driveoutput = subprocess.check_output(cmd2, shell=True).decode("utf-8").split(", ")
          #print (driveoutput)
     else:
          driveoutput = "", ""
     return drivestatus, driveoutput[0], driveoutput[1]

def TestConnection(Servers, ConnectionLastDown):
     Servers = Servers.split(";")
     #print (Servers)
     ConnectionUp = int(SysUpS) - int(ConnectionLastDown) # calculate time without internet down
     ConnectionUp = str(round(ConnectionUp/TimeDenom)) # convert to string
     #ConnectionUp = str(round(ConnectionUp)) # convert to string
     #ConnectionUpspaces = "   "[0:3-len(ConnectionUp)] # calculate trailing spaces for dashboard
     pingsuccesscount = 0
     for i in range(len(Servers)):
          cmd = "/bin/ping -c 1 -w 2 {} | grep {} -c".format(Servers[i], "\'1 received\'")
          try:
               pingsuccesscount += int(subprocess.check_output(cmd, shell=True).decode("utf-8"))
          except subprocess.CalledProcessError as e:
               nothing = 0
          if pingsuccesscount == len(Servers):
               ConnectionStatus = 'OKx'
          elif pingsuccesscount > 0:
               ConnectionStatus = 'OKp'
          else:
               ConnectionLastDown = SysUpS # Update last known moment with internet down (measured in time up of device)
               ConnectionStatus = 'NOd'
               ConnectionUp = ""
     return ConnectionStatus, ConnectionUp, ConnectionLastDown

def SetColor(Service):
     if Service[0:3] in ('OKx'):
          StatCol = "#00FF00"
     elif Service[0:3] in ('T1n', 'T2n', 'T3n', 'UVn', 'NOd', 'ERx'):
          StatCol = "#FF5733"
     elif Service[0:3] in ('T1p', 'T2p', 'T3p', 'UVp', 'OKp'):
          StatCol = "#FCA903"
     else:
          StatCol = "#808080"
     return StatCol

while True:
     # Draw a black filled box to clear the image.
     #draw.rectangle((0, 0, width, height), outline=0, fill=0)

     if LowRefreshCount == 1:
          # IP address (only in rare cases it changes during a running session)
          #cmd = "hostname -I | cut -d' ' -f1 | tr -d ."
          cmd = "hostname -I | cut -d' ' -f1"
          IP = subprocess.check_output(cmd, shell=True).decode("utf-8").split(".")
          #print (IP)
          if len(IP)>2:
               IP1 = IP[0] + "   "[0:len(IP[1])] + IP[2]
               IP2 = "   "[0:len(IP[0])] + IP[1] + "   "[0:len(IP[2])] + IP[3]
          else:
               IP1 = ""
               IP2 = ""
          # Disk usage root partition
          cmd = 'df -h | awk \'$NF=="/"{printf "%s", $5}\''
          Disk = subprocess.check_output(cmd, shell=True).decode("utf-8")
          Diskspaces = "  "[0:4-len(Disk)]
          # Determine how granular up time needs to be displayed (close to boot up it is displayed in sec)
          cmd = "cat /proc/uptime | awk '{printf \"%.0f\", $1}'"
          SysUpS = subprocess.check_output(cmd, shell=True).decode("utf-8")
          if int(SysUpS) < 900:
               SysUp = SysUpS
               UnitTime = "SECS"
               TimeDenom = 1
          elif int(SysUpS) < 720*60:
               UnitTime = "MINS"
               SysUp = str(round(int(SysUpS) / 60))
               TimeDenom = 60
          else:
               UnitTime = "DAYS"
               SysUp = str(round(int(SysUpS) / (3600*24)))
               TimeDenom = 3600*24
          SysUpspaces = "   "[0:3-len(SysUp)]

          #LowRefreshCount = 1
     else:
          none=0
          #LowRefreshCount += 1

     CPU = CpuUsage()
     CPUspaces = "  "[0:3-len(CPU)]

     cmd = "cat /sys/class/thermal/thermal_zone0/temp |  awk '{printf \"%.0f\", $(NF-0) / 1000}'"  # pylint: disable=line-too-long
     Temp = subprocess.check_output(cmd, shell=True).decode("utf-8")#

     cmd = "free -m | awk 'NR==2{printf \"%.0f\", $3*100/$2 }'"
     RAM = subprocess.check_output(cmd, shell=True).decode("utf-8")
     RAMspaces = "  "[0:3-len(RAM)]

     cmd = "vcgencmd get_throttled | sed s/'throttled=0x'// | perl -ne 'printf \"%020b\\n\", hex($_)'"
     ThrottleAll = subprocess.check_output(cmd, shell=True).decode("utf-8")
     Throttle = int(ThrottleAll[0:4]) + int(ThrottleAll[16:20]) + 1111
     Throttle = str(Throttle)

     if Throttle[3:4] == '3':
          Power = 'UVn'
          SysUpLastPowerIssue = SysUpS # Update last known moment with power issue (measured in time up of device)
     elif Throttle[3:4] == '2':
          Power = 'UVp'
     else:
          Power = 'OKx'

     PowerUp = int(SysUpS) - int(SysUpLastPowerIssue) # calculate time without power issue
     PowerUp = str(round(PowerUp/TimeDenom)) # convert to string
     #PowerUpspaces = "   "[0:3-len(PowerUp)] # calculate trailing spaces for dashboard

     if Throttle[1:2] == '3':
          Sys = 'T3n'
     elif Throttle[2:3] == '3':
          Sys = 'T2n'
     elif Throttle[0:1] == '3':
          Sys = 'T1n'
     elif Throttle[1:2] == '2':
          Sys = 'T3p'
     elif Throttle[2:3] == '2':
          Sys = 'T2p'
     elif Throttle[0:1] == '2':
          Sys = 'T1p'
     else:
          Sys = 'OKx'

     # Create screen picture
     x = indent
     y = padding

     draw.rectangle((0, y+1, 128, y + 3 * line_height), outline="#000000", fill="#000000")

     draw_text_buster((x, y), "T    |CPU    |RAM    ".format(Temp, CPUspaces, CPU, RAMspaces, RAM), font=font1, fill="#0077FF")
     draw_text_buster((x, y), "  {}C    {}{}%    {}{}%".format(Temp, CPUspaces, CPU, RAMspaces, RAM), font=font1, fill="#FFFFFF")
     y += line_height
     draw_text_buster((x, y), "DISK    |", font=font1, fill="#0077FF")
     draw_text_buster((x, y), "    {}{}".format(Diskspaces, Disk), font=font1, fill="#FFFFFF")
     draw_text_buster((x, y), "         {}".format(IP1), font=font1, fill="#FFFFFF")
     draw_text_buster((x, y), "         {}".format(IP2), font=font1, fill="#FF00FF")
     y += line_height
     #draw.rectangle((x-1, y+1, x-1+width, y+9), outline=(11, 103, 97), fill=(11, 103, 97))
     #draw.rectangle((x+1, y+2, x+6, y+7), outline="#0077FF", fill="#0077FF")
     activity_positions = ((2, 2), (6, 2), (6, 6), (2, 6))
     for index, (dx, dy) in enumerate(activity_positions):
          color = "#00FF00" if index < activity_step else "#000000"
          draw.rectangle((x+dx, y+dy, x+dx+2, y+dy+2), fill=color)
     activity_step = (activity_step + 1) % 5
     draw_text_buster((x, y), "  SERVICE UP ({})".format(UnitTime), font=font1, fill="#0077FF")

     #y += spacing
     #y += spacing
     #StatusColor = SetColor(Power)
     #draw.rectangle((x-1, y+1, x+12, y+9), outline=StatusColor, fill=StatusColor)
     #draw_text_buster((x, y), "{}                   ".format(Power[0:2]), font=font1, fill="#000000")

     for i in range(len(LINES)):
          y += spacing + LINES[i][1]

          if LINES[i][3] == 'System':
               StatusColor = SetColor(Sys)
               if LINES[i][0] == 'S':
                    draw.rectangle((0 + LINES[i][2], y, 64 + LINES[i][2], y + spacing), outline=0, fill=0)
                    draw_text_buster((x-3+LINES[i][2], y), "   {}".format(SysName[0:4]), font=font1, fill="#FFFFFF")
                    draw_text_buster((x+LINES[i][2], y), "      {}{}".format("     "[:1+3-len(SysUp)], SysUp), font=font1, fill="#FFFFFF")
               else:
                    draw.rectangle((0, y, 128, y + spacing), outline=0, fill=0)
                    draw_text_buster((x-3, y), "   {} {}".format(SysName, SysOSversion), font=font1, fill="#FFFFFF")
                    draw_text_buster((x, y), "    {}{}".format("                 "[:17-len(SysUp)], SysUp), font=font1, fill="#FFFFFF")
               draw.rectangle((x-1+LINES[i][2], y+1, x+12+LINES[i][2], y+9), outline=StatusColor, fill=StatusColor)
               draw_text_buster((x+LINES[i][2], y), "{}                   ".format(Sys[0:2]), font=font1, fill="#000000")

          if LINES[i][3] == 'Power':
               StatusColor = SetColor(Power)
               if LINES[i][0] == 'S':
                    draw.rectangle((0 + LINES[i][2], y, 64 + LINES[i][2], y + spacing), outline=0, fill=0)
                    draw_text_buster((x-3+LINES[i][2], y), "   POWR", font=font1, fill="#0077FF")
                    draw_text_buster((x+LINES[i][2], y), "      {}{}".format("     "[:1+3-len(PowerUp)], PowerUp), font=font1, fill="#0077FF")
               else:
                    draw.rectangle((0, y, 128, y + spacing), outline=0, fill=0)
                    #draw_text_buster((x-3, y), "   {} {}".format(SysName, SysOSversion), font=font1, fill="#FFFFFF")
                    draw_text_buster((x-3, y), "   POWER", font=font1, fill="#0077FF")
                    draw_text_buster((x, y), "    {}{}".format("                 "[:17-len(PowerUp)], PowerUp), font=font1, fill="#0077FF")
               draw.rectangle((x-1+LINES[i][2], y+1, x+12+LINES[i][2], y+9), outline=StatusColor, fill=StatusColor)
               draw_text_buster((x+LINES[i][2], y), "{}                   ".format(Power[0:2]), font=font1, fill="#000000")

          elif (LINES[i][3] == '0' and FirstRun) or (LINES[i][3] == 'H') or (LINES[i][3] == 'M' and MediumRefreshCount == 1) or (LINES[i][3] == 'L' and LowRefreshCount == 1):
               if LINES[i][0] == 'S':
                    draw.rectangle((0 + LINES[i][2], y, 64 + LINES[i][2], y + spacing), outline=0, fill=0)
               else:
                    draw.rectangle((0, y, 128, y + spacing), outline=0, fill=0)
               if LINES[i][4] in ("Service", "SystemCtl"):
                    LINESTATUS = LINES[i] + list(ServiceStatus(LINES[i][5], LINES[i][4]))
                    StatusColor = SetColor(LINESTATUS[7])
                    draw.rectangle((x-1+LINES[i][2], y+1, x+12+LINES[i][2], y+9), outline=StatusColor, fill=StatusColor)
                    draw_text_buster((x+LINES[i][2], y), "{}                   ".format(LINESTATUS[7][0:2]), font=font1, fill="#000000")
                    if LINES[i][0] == 'S':
                         draw_text_buster((x-3+LINES[i][2], y), "   {}".format(LINESTATUS[6]), font=font1, fill=StatusColor)
                         draw_text_buster((x+LINES[i][2], y), "      {}{}".format("     "[:1+3-len(LINESTATUS[8])], LINESTATUS[8]), font=font1, fill=StatusColor)
                    else:
                         draw_text_buster((x-3, y), "   {}".format(LINESTATUS[6]), font=font1, fill=StatusColor)
                         draw_text_buster((x, y), "   {}{}".format("                 "[:1+17-len(LINESTATUS[8])], LINESTATUS[8]), font=font1, fill=StatusColor)
               elif LINES[i][4] == 'Drive':
                    LINESTATUS = LINES[i] + list(DriveStatus(LINES[i][5]))
                    StatusColor = SetColor(LINESTATUS[7])
                    draw.rectangle((x-1+LINES[i][2], y+1, x+12+LINES[i][2], y+9), outline=StatusColor, fill=StatusColor)
                    draw_text_buster((x+LINES[i][2], y), "{}                   ".format(LINESTATUS[7][0:2]), font=font1, fill="#000000")
                    draw_text_buster((x-3, y), "   {}".format(LINESTATUS[6]), font=font1, fill=StatusColor)
                    draw_text_buster((x, y), "             {}{}{}{}%".format("    "[0:4-len(LINESTATUS[8])], LINESTATUS[8], "   "[0:3-len(LINESTATUS[9])], LINESTATUS[9]), font=font1, fill=StatusColor)
               elif LINES[i][4] == 'DrivePercent':
                    LINESTATUS = LINES[i] + list(DriveStatus(LINES[i][5]))
                    StatusColor = SetColor(LINESTATUS[7])
                    offset = LINES[i][2]
                    draw.rectangle((x-1+offset, y+1, x+12+offset, y+9), outline=StatusColor, fill=StatusColor)
                    draw_text_buster((x+offset, y), "{}".format(LINESTATUS[7][0:2]), font=font1, fill="#000000")
                    draw_text_buster((x-3+offset, y), "   {}".format(LINESTATUS[6][:4]), font=font1, fill=StatusColor)
                    draw_text_buster((x+offset, y), "       {}%".format(LINESTATUS[9]), font=font1, fill=StatusColor)
               elif LINES[i][4] == 'Connectivity':
                    if len(LINES[i]) == 7:
                         LINES[i] = LINES[i] + [ConnectionLastDown]
                    LINESTATUS = LINES[i] + list(TestConnection(LINES[i][6], LINES[i][7]))
                    LINES[i][7] = LINESTATUS[10]
                    StatusColor = SetColor(LINESTATUS[8])
                    draw.rectangle((x-1+LINES[i][2], y+1, x+12+LINES[i][2], y+9), outline=StatusColor, fill=StatusColor)
                    draw_text_buster((x+LINES[i][2], y), "{}                   ".format(LINESTATUS[8][0:2]), font=font1, fill="#000000")
                    if LINES[i][0] == 'S':
                         draw_text_buster((x-3+LINES[i][2], y), "   {}".format(LINESTATUS[5]), font=font1, fill=StatusColor)
                         draw_text_buster((x+LINES[i][2], y), "      {}{}".format("     "[:1+3-len(LINESTATUS[9])], LINESTATUS[9]), font=font1, fill=StatusColor)
                    else:
                         draw_text_buster((x-3, y), "   {}".format(LINESTATUS[5]), font=font1, fill=StatusColor)
                         draw_text_buster((x, y), "   {}{}".format("                 "[:1+17-len(LINESTATUS[9])], LINESTATUS[9]), font=font1, fill=StatusColor)
                    #print (LINESTATUS)
#                    draw_text_buster((x-3, y), "   {}{}{}".format(LINESTATUS[5],"                 "[:1+17-len(LINESTATUS[5])-len(LINESTATUS[9])],LINESTATUS[9]), font=font1, fill=StatusColor)
               elif LINES[i][4] == 'Header':
                    draw_text_buster((x, y), LINES[i][5], font=font1, fill="#0077FF")
                    FirstRun = False
               else:
                    Non = 0
          else:
               Non = 1

     if MediumRefreshCount == LoopsBeforeRefreshMedium:
          MediumRefreshCount = 1
     else:
          MediumRefreshCount += 1
     if LowRefreshCount == LoopsBeforeRefreshLow:
          LowRefreshCount = 1
     else:
          LowRefreshCount += 1

     # Save screenshot independently of physical OLED availability.
     gif_buffer = BytesIO()
     image.save(gif_buffer, "GIF")
     gif_content = gif_buffer.getvalue()
     atomic_gif_write(OLED_GIF, gif_content)
     publish_remote_pinoc(gif_content)
     update_display(image)
     time.sleep(RefreshTime)


