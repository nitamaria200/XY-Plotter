#include <Servo.h>
#include <Wire.h>
#include <LiquidCrystal.h>

const uint8_t X_STEP = 2;
const uint8_t Y_STEP = 3;
const uint8_t X_DIR = 5;
const uint8_t Y_DIR = 6;
const uint8_t EN_PIN = 8;      
const uint8_t SERVO_PIN = 11;  
const uint8_t PAPER_PIN = 12;  
const uint8_t LCD_RS = A1;     
const uint8_t LCD_E  = A2;     
const uint8_t LCD_D4 = A3;     
const uint8_t LCD_D5 = A0;     
const uint8_t LCD_D6 = 4;     
const uint8_t LCD_D7 = 7;      

const bool USE_PAPER_SENSOR = true;        
const uint8_t PAPER_DETECTED_LEVEL = HIGH; 

const bool USE_LIGHT_SENSOR = true;        
const float DARK_LUX = 50;                 // less light than this (in lux) = too dark for a photo
const uint8_t BH1750_ADDRESS = 0x23;       // 0x23 when ADDR is not connected (or to GND)

const float STEPS_PER_MM = 160.0; // motor steps for 1 mm 
const float MAX_X = 155.0;        
const float MAX_Y = 244.0;        
const float TRAVEL_SPEED = 10.0;  
const float DRAW_SPEED = 5.0;     
const float START_SPEED = 3.0;    
const long RAMP_STEPS = 300;      

const bool INVERT_X = false;      
const bool INVERT_Y = false;      

const uint8_t PEN_UP_ANGLE = 0;     // pen lifted (checked with G0 / G1 in the Serial Monitor)
const uint8_t PEN_DOWN_ANGLE = 180; 
const uint16_t PEN_DELAY_MS = 400;  

LiquidCrystal lcd(LCD_RS, LCD_E, LCD_D4, LCD_D5, LCD_D6, LCD_D7);
Servo pen;

bool drawing = false;     
bool idle = false;        
bool stopped = false;     
long curX = 0, curY = 0;  
bool penIsDown = true;    
unsigned int commandCount = 0;

char lineBuf[64];
uint8_t lineLen = 0;

// smiley face character for the LCD
byte SMILEY[8] = {
  B00000,
  B01010,
  B01010,
  B00000,
  B10001,
  B01110,
  B00000,
  B00000
};

void lcdLine(uint8_t row, const char* text) {
  lcd.setCursor(0, row);
  uint8_t i = 0;
  for (; i < 16 && text[i] != '\0'; i++) lcd.print(text[i]);
  for (; i < 16; i++) lcd.print(' ');
}

void showText(const char* line1, const char* line2) {
  idle = false;
  lcdLine(0, line1);
  lcdLine(1, line2);
  
  Serial.print("# ");
  Serial.print(line1);
  if (line2[0] != '\0') {
    Serial.print(" | ");
    Serial.print(line2);
  }
  Serial.println();
}

bool paperPresent();  
float readLux(); 

bool tooDark() {
  if (!USE_LIGHT_SENSOR) return false;
  float lux = readLux();
  return lux >= 0 && lux < DARK_LUX;   
}

const char* idleMessage() {
  if (!paperPresent()) return "No paper!";
  if (tooDark()) return "Too dark (photo)";
  return "Use laptop app";
}

void showReady() {
  showText("Ready", idleMessage());
  idle = true;
}

void updateIdleScreen() {
  static unsigned long lastCheck = 0;
  static const char* lastMessage = "";
  if (!idle || millis() - lastCheck < 1000) return;
  lastCheck = millis();
  const char* msg = idleMessage();
  if (msg != lastMessage) {
    lastMessage = msg;
    showReady();
  }
}

void showDone() {
  showText("Done!", "");
  lcd.setCursor(6, 0);
  lcd.write(byte(0));  // smiley
}

void showDrawingProgress() {
  char buf[17];
  snprintf(buf, sizeof(buf), "Lines: %u", commandCount);
  showText("Drawing...", buf);
}

void penUp() {
  if (penIsDown) {
    pen.write(PEN_UP_ANGLE);
    delay(PEN_DELAY_MS);
    penIsDown = false;
  }
}

void penDown() {
  if (!penIsDown) {
    pen.write(PEN_DOWN_ANGLE);
    delay(PEN_DELAY_MS);
    penIsDown = true;
  }
}

bool paperPresent() {
  if (!USE_PAPER_SENSOR) return true; 
  return digitalRead(PAPER_PIN) == PAPER_DETECTED_LEVEL;
}

bool readLine();  


bool waitForPaper() {
  showText("No paper!", "Paused");
  while (!paperPresent()) {
    if (readLine() && strcmp(lineBuf, "ABORT") == 0) return false;
  }
  delay(1000);  
  showDrawingProgress();
  return true;
}

void startLightSensor() {
  Wire.begin();
#if defined(WIRE_HAS_TIMEOUT)
  Wire.setWireTimeout(3000, true);  
#endif
  Wire.beginTransmission(BH1750_ADDRESS);
  Wire.write(0x01);                 // power on
  Wire.endTransmission();
  Wire.beginTransmission(BH1750_ADDRESS);
  Wire.write(0x10);                 // continuous high-resolution mode
  Wire.endTransmission();
}

// BH1750: returns the light in lux, or -1 if the sensor does not answer.
float readLux() {
  if (Wire.requestFrom(BH1750_ADDRESS, (uint8_t)2) != 2) return -1;
  uint16_t raw = (Wire.read() << 8) | Wire.read();
  return raw / 1.2;
}

// Before a webcam photo: is there enough light?
void checkLight() {
  float lux = USE_LIGHT_SENSOR ? readLux() : -1;
  if (lux < 0) {
    Serial.println("LIGHT NOSENSOR");
    return;
  }
  Serial.print("# Light: ");
  Serial.print((int)lux);
  Serial.println(" lux");
  if (lux >= DARK_LUX) {
    showText("Light OK", "Taking photo...");
    Serial.println("LIGHT OK");
  } else {
    showText("Too dark!", "Photo may be bad");
    Serial.println("LIGHT DARK");
  }
}

void stepPulse(uint8_t pin) {
  digitalWrite(pin, HIGH);
  delayMicroseconds(3);
  digitalWrite(pin, LOW);
}

// Straight-line move to (tx, ty) in steps, both motors together (Bresenham).
void moveSteps(long tx, long ty, float speed) {
  long dx = tx - curX;
  long dy = ty - curY;
  digitalWrite(X_DIR, ((dx >= 0) != INVERT_X) ? HIGH : LOW);
  digitalWrite(Y_DIR, ((dy >= 0) != INVERT_Y) ? HIGH : LOW);

  long ax = labs(dx);
  long ay = labs(dy);
  long total = max(ax, ay);
  if (total == 0) return;

  float fastDelay = 1000000.0 / (speed * STEPS_PER_MM);
  float slowDelay = 1000000.0 / (START_SPEED * STEPS_PER_MM);
  long errX = total / 2;
  long errY = total / 2;

  for (long i = 0; i < total; i++) {
    errX += ax;
    if (errX >= total) { errX -= total; stepPulse(X_STEP); }
    errY += ay;
    if (errY >= total) { errY -= total; stepPulse(Y_STEP); }

    // speed up at the start, slow down at the end
    long rampPos = min(i, total - 1 - i);
    float d = fastDelay;
    if (rampPos < RAMP_STEPS) {
      d = slowDelay + (fastDelay - slowDelay) * rampPos / RAMP_STEPS;
    }
    delayMicroseconds((unsigned int)d);
  }
  curX = tx;
  curY = ty;
}

void moveTo(float x, float y, float speed) {
  x = constrain(x, 0, MAX_X);
  y = constrain(y, 0, MAX_Y);
  moveSteps(lround(x * STEPS_PER_MM), lround(y * STEPS_PER_MM), speed);
}

// Lifts the pen and goes back to the start corner (0,0).
void homeAll() {
  penUp();
  showText("Going home...", "");
  moveTo(0, 0, TRAVEL_SPEED);
}

// Stopped while waiting for paper: lift the pen, tell the laptop
void stopNow() {
  drawing = false;
  stopped = true;
  Serial.println("STOP");
  homeAll();
  showText("Stopped", "Use laptop app");
}

bool readLine() {
  while (Serial.available()) {
    char c = Serial.read();
    if (c == '\n' || c == '\r') {
      if (lineLen == 0) continue;
      lineBuf[lineLen] = '\0';
      lineLen = 0;
      return true;
    }
    if (lineLen < sizeof(lineBuf) - 1) lineBuf[lineLen++] = toupper(c);
  }
  return false;
}

bool moveCommand(char* line, bool drawLine) {
  float x = curX / STEPS_PER_MM;
  float y = curY / STEPS_PER_MM;
  char* p = strchr(line, 'X');
  if (p) x = atof(p + 1);
  p = strchr(line, 'Y');
  if (p) y = atof(p + 1);

  if (!drawLine) {
    penUp();
    moveTo(x, y, TRAVEL_SPEED);
    return true;
  }
  if (!paperPresent()) {          // paper removed while drawing: pause
    penUp();
    if (!waitForPaper()) return false;
  }
  penDown();
  moveTo(x, y, DRAW_SPEED);
  return true;
}

void processLine(char* line) {
  while (*line == ' ') line++;
  if (*line == '\0') { Serial.println("ok"); return; }

  if (strcmp(line, "START") == 0) {
    if (!paperPresent()) {
      showText("No paper!", "Put paper on");
      Serial.println("error: no paper");
      return;
    }
    stopped = false;
    pen.write(PEN_UP_ANGLE);   // always lift the pen first, whatever state we think it's in
    delay(PEN_DELAY_MS);
    penIsDown = false;
    homeAll();
    drawing = true;
    commandCount = 0;
    showText("Drawing...", "");

  } else if (line[0] == 'G') {
    int g = atoi(line + 1);              // G0, G1 or G28
    if (g == 28) {
      stopped = false;
      homeAll();
      showReady();
    } else if (g == 0 || g == 1) {
      if (stopped) { Serial.println("error: stopped"); return; }
      if (!moveCommand(line, g == 1)) { stopNow(); return; }
      commandCount++;
      if (drawing && commandCount % 25 == 0) showDrawingProgress();
    } else {
      Serial.println("error: unknown command");
      return;
    }

  } else if (strcmp(line, "M2") == 0) {
    homeAll();
    drawing = false;
      showDone();

  } else if (strcmp(line, "LIGHT") == 0) {
    checkLight();

  } else if (strcmp(line, "READY") == 0) {    // photo taken: back to the Ready screen
    showReady();

  } else if (strcmp(line, "PENTEST") == 0) {
    showText("Pen test", "");
    penDown();
    delay(500);
    penUp();
    showReady();

  } else if (strcmp(line, "ABORT") == 0) {
    drawing = false;
      homeAll();
    showReady();

  } else {
    Serial.println("error: unknown command");
    return;
  }
  Serial.println("ok");
}


void setup() {
  Serial.begin(115200);

  pinMode(X_STEP, OUTPUT);
  pinMode(Y_STEP, OUTPUT);
  pinMode(X_DIR, OUTPUT);
  pinMode(Y_DIR, OUTPUT);
  pinMode(EN_PIN, OUTPUT);
  digitalWrite(EN_PIN, LOW);  // motors on

  pinMode(PAPER_PIN, INPUT_PULLUP);

  lcd.begin(16, 2);
  lcd.createChar(0, SMILEY);

  pen.attach(SERVO_PIN, 500, 2500);   // 500-2500 us pulses = the full 0-180 degree range
  penUp();

  showText("Pen Plotter", "Starting...");
  if (USE_LIGHT_SENSOR) startLightSensor();   // after the LCD, so the LCD always works
  delay(800);
  showReady();
}

void loop() {
  if (readLine()) processLine(lineBuf);
  updateIdleScreen();
}
