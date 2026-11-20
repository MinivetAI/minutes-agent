#ifndef FOOD_AGENT_LOGGING_H
#define FOOD_AGENT_LOGGING_H

void food_log(const char *level, const char *fmt, ...);

#define LOG_INFO(...) food_log("INFO", __VA_ARGS__)
#define LOG_WARN(...) food_log("WARN", __VA_ARGS__)
#define LOG_ERROR(...) food_log("ERROR", __VA_ARGS__)

#endif
