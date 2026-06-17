console.log("RFID Bus Fare System Loaded");

// Smooth navigation helper (optional future use)
function goTo(page) {
    window.location.href = page;
}

//Button click animation (optional enhancement)
document.addEventListener("DOMContentLoaded", function () {

    const buttons = document.querySelectorAll("button");

    buttons.forEach(btn => {
        btn.addEventListener("click", function () {
            this.style.transform = "scale(0.95)";

            setTimeout(() => {
                this.style.transform = "scale(1)";
            }, 150);
        });
    });

});
console.log("RFID Bus Fare System Loaded");

// Smooth navigation helper (optional future use)
function goTo(page) {
    window.location.href = page;
}

document.addEventListener("DOMContentLoaded", function () {

    // Button click animation
    const buttons = document.querySelectorAll("button");
    buttons.forEach(btn => {
        btn.addEventListener("click", function () {
            this.style.transform = "scale(0.95)";
            setTimeout(() => { this.style.transform = "scale(1)"; }, 150);
        });
    });

    // Mobile hamburger menu toggle
    const toggle = document.getElementById("nav-toggle");
    const menu = document.getElementById("nav-menu");
    if (toggle && menu) {
        toggle.addEventListener("click", function () {
            menu.classList.toggle("open");
        });
        // close the menu after tapping a link
        menu.querySelectorAll("a").forEach(a => {
            a.addEventListener("click", () => menu.classList.remove("open"));
        });
    }

});