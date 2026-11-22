#pragma once
#include <functional>
#include <memory>
#include <cstdint>
namespace rex::system { class IInputSystem; }
namespace rex::ui { class Window; }
namespace rex::input { class InputDriver; }
std::unique_ptr<rex::input::InputDriver> MakePsuKeyboardTaps(
    rex::ui::Window* window, std::function<bool()> active);
void InstallPsuKeyboardTaps(rex::system::IInputSystem* input,
                                 rex::ui::Window* window,
                                 std::function<bool()> active);
// One USB boot-keyboard report per guest poll, including release transitions.
bool ReadPsuKeyboardReport(uint8_t report[8]);
