if (typeof i18nMessages === 'undefined') {
    var i18nMessages = {
        // General dialog buttons
        confirm: gettext("Confirm"),
        close: gettext("Close"),
        cancel: gettext("Cancel"),
        selected: gettext("Selected"),
        uploading: gettext("Uploading..."),
        emptyMessages: gettext("No Records found"),
        downloadExcel: gettext("Do you want to download the excel file?"),
        downloadTemplate: gettext("Do you want to download the template?"),
        noRowsSelected: gettext("No rows are selected from the records."),
        confirmBulkDelete: gettext("Do you really want to delete all the selected records?"),
        confirmBulkArchive: gettext("Do you really want to archive all the selected records?"),
        confirmBulkReject: gettext("Do you really want to approve all the selected requests?"),
        confirmBulkApprove: gettext("Do you really want to approve all the selected requests?"),
        confirmBulkUnArchive: gettext("Do you really want to unarchive all the selected records?"),
    }
}

var confirmModal = {
    ar: "تأكيد",
    de: "Bestätigen",
    es: "Confirmar",
    en: "Confirm",
    fr: "Confirmer",
};

var cancelModal = {
    ar: "إلغاء",
    de: "Abbrechen",
    es: "Cancelar",
    en: "Cancel",
    fr: "Annuler",
};

function getCookie(name) {
    let cookieValue = null;
    if (document.cookie && document.cookie !== "") {
        const cookies = document.cookie.split(";");
        for (let i = 0; i < cookies.length; i++) {
            const cookie = cookies[i].trim();
            // Does this cookie string begin with the name we want?
            if (cookie.substring(0, name.length + 1) === name + "=") {
                cookieValue = decodeURIComponent(
                    cookie.substring(name.length + 1)
                );
                break;
            }
        }
    }
    return cookieValue;
}

function handleSidebarToggle() {
    // Delay the execution slightly to allow existing toggle logic to finish
    setTimeout(() => {
        const isOpen = !$('.oh-wrapper-main').hasClass('oh-wrapper-main--closed');
        localStorage.setItem('sidebarOpen', isOpen);
    }, 50);
}

function addToSelectedId(newIds, storeKey) {
    ids = JSON.parse($(`#${storeKey}`).attr("data-ids") || "[]");

    ids = [...ids, ...newIds.map(String)];
    ids = Array.from(new Set(ids));
    $(`#${storeKey}`).attr("data-ids", JSON.stringify(ids));
}

function togglePublicComments() {
    if ($('#id_disable_comments').is(':checked')) {
        $('#id_public_comments').prop('checked', false);
        $('#id_public_comments_parent_div').hide();
    } else {
        $('#id_public_comments_parent_div').show();
    }
}

function attendanceDateChange(selectElement) {
    var selectedDate = selectElement.val();
    let parentForm = selectElement.parents().closest("form");
    var shiftId = parentForm.find("[name=shift_id]").val();

    $.ajax({
        type: "post",
        url: "/attendance/update-date-details/",
        data: {
            csrfmiddlewaretoken: getCookie("csrftoken"),
            attendance_date: selectedDate,
            shift_id: shiftId,
        },
        success: function (response) {
            parentForm.find("[name=minimum_hour]").val(response.minimum_hour);
        },
    });
}

function getAssignedLeave(employeeElement) {
    var employeeId = employeeElement.val();
    $.ajax({
        type: "get",
        url: "/payroll/get-assigned-leaves",
        data: { employeeId: employeeId },
        dataType: "json",
        success: function (response) {
            let rows = "";
            for (let index = 0; index < response.length; index++) {
                const element = response[index];
                rows =
                    rows +
                    `<tr class="toggle-highlight">
                        <td class="text-sm p-3 text-[#666] rounded-lg">${element.leave_type_id__name}</td>
                        <td class="text-sm p-3 text-[#666] rounded-lg">${element.available_days}</td>
                        <td class="text-sm p-3 text-[#666] rounded-lg">${element.carryforward_days}</td>
                    </tr>`;
            }
            $("#availableTableBody").html($(rows));
            let newLeaves = "";
            for (let index = 0; index < response.length; index++) {
                const leave = response[index];
                newLeaves =
                    newLeaves +
                    `<option value="${leave.leave_type_id__id}">${leave.leave_type_id__name}</option>`;
            }
            $("#id_leave_type_id").html(newLeaves);
            removeHighlight();
        },
    });
}
function selectSelected(viewId, storeKey = "selectedInstances") {
    ids = JSON.parse($(`#${storeKey}`).attr("data-ids") || "[]");
    $.each(ids, function (indexInArray, valueOfElement) {
        $(
            `${viewId} .oh-sticky-table__tbody .list-table-row[value=${valueOfElement}]`
        )
            .prop("checked", true)
            .change();
        $(`${viewId} tbody .list-table-row[value=${valueOfElement}]`)
            .prop("checked", true)
            .change();
    });

    $(
        `${viewId} .oh-sticky-table__tbody .list-table-row,${viewId} tbody .list-table-row`
    ).change(function (e) {
        id = $(this).val();
        ids = JSON.parse($(`#${storeKey}`).attr("data-ids") || "[]");

        // Convert to Set to ensure uniqueness, then back to array
        ids = Array.from(new Set(ids));

        if ($(this).is(":checked")) {
            // Checkbox is checked - add if not already present
            if (!ids.includes(id)) {
                ids.push(id);
            }
        } else {
            // Checkbox is unchecked - remove if present
            let index = ids.indexOf(id);
            if (index !== -1) {
                ids.splice(index, 1);
            }
        }

        // Update the data attribute with the modified array
        $(`#${storeKey}`).attr("data-ids", JSON.stringify(ids));

        // Update count and show/hide buttons after every change
        if (viewId) {
            let cleanViewId = viewId.replace('#', '');
            reloadSelectedCount($(`#count_${cleanViewId}`), storeKey);
            reloadSelectedCount($(`.count_${cleanViewId}`), storeKey);
        }
    });

    if (viewId) {
        let cleanViewId = viewId.replace('#', '');
        reloadSelectedCount($(`#count_${cleanViewId}`), storeKey);
    }
}

// Switch General Tab
function switchGeneralTab(e) {
    // DO NOT USE GENERAL TABS TWICE ON A SINGLE PAGE.
    e.preventDefault();
    e.stopPropagation();
    let clickedEl = e.target.closest(".oh-general__tab-link");
    let targetSelector = clickedEl.dataset.target;

    // Remove active class from all the tabs
    $(".oh-general__tab-link").removeClass("oh-general__tab-link--active");
    // Remove active class to the clicked tab
    clickedEl.classList.add("oh-general__tab-link--active");

    // Hide all the general tabs
    $(".oh-general__tab-target").addClass("d-none");
    // Show the tab with the chosen target
    $(`.oh-general__tab-target${targetSelector}`).removeClass("d-none");
}

function toggleReimbursmentType(element) {
    if (element.val() == "reimbursement") {
        $("#genericModalBody [name=attachment]").parent().show();
        $("#genericModalBody [name=attachment]").attr("required", true);
        $("#genericModalBody [name=leave_type_id]")
            .parent().parent()
            .hide()
            .attr("required", false);
        $("#genericModalBody [name=cfd_to_encash]")
            .parent().parent()
            .hide()
            .attr("required", false);
        $("#genericModalBody [name=ad_to_encash]")
            .parent().parent()
            .hide()
            .attr("required", false);
        $("#genericModalBody [name=amount]")
            .parent().parent()
            .show()
            .attr("required", true);
        $("#genericModalBody #availableTable")
            .hide()
            .attr("required", false);
        $("#genericModalBody [name=bonus_to_encash]")
            .parent().parent()
            .hide()
            .attr("required", false);
    } else if (element.val() == "leave_encashment") {
        $("#genericModalBody [name=attachment]").parent().hide();
        $("#genericModalBody [name=attachment]").attr("required", false);
        $("#genericModalBody [name=leave_type_id]")
            .parent().parent()
            .show()
            .attr("required", true);
        $("#genericModalBody [name=cfd_to_encash]")
            .parent().parent()
            .show()
            .attr("required", true);
        $("#genericModalBody [name=ad_to_encash]")
            .parent().parent()
            .show()
            .attr("required", true);
        $("#genericModalBody [name=amount]")
            .parent().parent()
            .hide()
            .attr("required", false);
        $("#genericModalBody #availableTable")
            .show()
            .attr("required", true);
        $("#genericModalBody [name=bonus_to_encash]")
            .parent().parent()
            .hide()
            .attr("required", false);
        // #819
        $("#objectCreateModalTarget [name=employee_id]").trigger("change");
    } else if (element.val() == "bonus_encashment") {
        $("#genericModalBody [name=attachment]").parent().hide();
        $("#genericModalBody [name=attachment]").attr("required", false);
        $("#genericModalBody [name=leave_type_id]")
            .parent().parent()
            .hide()
            .attr("required", false);
        $("#genericModalBody [name=cfd_to_encash]")
            .parent().parent()
            .hide()
            .attr("required", false);
        $("#genericModalBody [name=ad_to_encash]")
            .parent().parent()
            .hide()
            .attr("required", false);
        $("#genericModalBody [name=amount]")
            .parent().parent()
            .hide()
            .attr("required", false);
        $("#genericModalBody #availableTable")
            .hide()
            .attr("required", false);
        $("#genericModalBody [name=bonus_to_encash]")
            .parent().parent()
            .show()
            .attr("required", true);
    }
}

function highlightRow(checkbox) {
    checkbox.closest(".oh-sticky-table__tr").removeClass("highlight-selected");
    checkbox.closest("tr").removeClass("highlight-selected");
    if (checkbox.is(":checked")) {
        checkbox.closest(".oh-sticky-table__tr").addClass("highlight-selected");
        checkbox.closest("tr").addClass("highlight-selected");
    }
}

function reloadSelectedCount(targetElement, storeKey = "selectedInstances") {
    var count = JSON.parse($(`#${storeKey}`).attr("data-ids") || "[]").length;
    id = targetElement.attr("id");
    if (id) {
        id = id.split("count_")[1];
    }
    if (count) {
        targetElement.html(count);
        targetElement.parent().removeClass("d-none");
        $(`#unselect_${id}, #export_${id}, #bulk_udate_${id}`).removeClass(
            "d-none"
        );
    } else {
        targetElement.parent().addClass("d-none");
        $(`#unselect_${id}, #export_${id}, #bulk_udate_${id}`).addClass(
            "d-none"
        );
    }
}

function removeHighlight() {
    setTimeout(function () {
        $(".toggle-highlight").removeClass("toggle-highlight");
    }, 200);
}

function removeId(element, storeKey = "selectedInstances") {
    id = element.val();
    viewId = element.attr("data-view-id");
    ids = JSON.parse($(`#${storeKey}`).attr("data-ids") || "[]");
    let elementToRemove = 5;
    if (ids[ids.length - 1] === id) {
        ids.pop();
    }
    ids = JSON.stringify(ids);
    $(`#${storeKey}`).attr("data-ids", ids);
}
function bulkStageUpdate(canIds, stageId, preStageId) {
    $.ajax({
        type: "POST",
        url: "/recruitment/candidate-stage-change?bulk=True",
        data: {
            csrfmiddlewaretoken: getCookie("csrftoken"),
            canIds: JSON.stringify(canIds),
            stageId: stageId,
        },
        success: function (response, textStatus, jqXHR) {
            if (jqXHR.status === 200) {
                $(`#stageLoad` + preStageId).click();
                $(`#stageLoad` + stageId).click();
            }
            if (response.message) {
                Swal.fire({
                    title: response.message,
                    text: `Total vacancy is ${response.vacancy}.`, // Using template literals
                    icon: "info",
                    confirmButtonText: "Ok",
                });
            }
        },
    });
}

function updateCandStage(canIds, stageId, preStageId) {
    $.ajax({
        type: "POST",
        url: "/recruitment/candidate-stage-change?bulk=false",
        data: {
            csrfmiddlewaretoken: getCookie("csrftoken"),
            canIds: canIds,
            stageId: stageId,
        },
        success: function (response, textStatus, jqXHR) {
            if (jqXHR.status === 200) {
                $(`#stageLoad` + preStageId).click();
                $(`#stageLoad` + stageId).click();
            }
            if (response.message) {
                Swal.fire({
                    title: response.message,
                    text: `Total vacancy is ${response.vacancy}.`, // Using template literals
                    icon: "info",
                    confirmButtonText: "Ok",
                });
            }
        },
    });
}

function checkSequence(element) {
    var preStageId = $(element).data("stage_id");
    var canIds = $(element).data("cand_id");
    var stageOrderJson = $(element).attr("data-stage_order");
    var stageId = $(element).val();

    var parsedStageOrder = JSON.parse(stageOrderJson);

    var stage = parsedStageOrder.find((stage) => stage.id == stageId);
    var preStage = parsedStageOrder.find((stage) => stage.id == preStageId);
    var stageOrder = parsedStageOrder.map((stage) => stage.id);

    if (
        stageOrder.indexOf(parseInt(stageId)) !=
        stageOrder.indexOf(parseInt(preStageId)) + 1 &&
        stage.type != "cancelled"
    ) {
        Swal.fire({
            title: "Confirm",
            text: `Are you sure to change the candidate from ${preStage.stage} stage to ${stage.stage} stage`,
            icon: "info",
            showCancelButton: true,
            confirmButtonColor: "#008000",
            cancelButtonColor: "#d33",
            confirmButtonText: "Confirm",
        }).then(function (result) {
            if (result.isConfirmed) {
                updateCandStage(canIds, stageId, preStageId);
            }
        });
    } else {
        updateCandStage(canIds, stageId, preStageId);
    }
}

function reloadMessage(e) {
    $("#reloadMessagesButton").click();
}

function htmxLoadIndicator(e) {
    var target = $(e).attr("hx-target");
    var table = $(target).find("table");
    var card = $(target).find(".oh-card__body");
    var kanban = $(target).find(".oh-kanban-card");

    if (table.length) {
        table.addClass("is-loading");
        table.find("th, td").empty();
    }
    if (card.length) {
        card.addClass("is-loading");
    }
    if (kanban.length) {
        kanban.addClass("is-loading");
    }
    if (!table.length && !card.length && !kanban.length) {
        $(target).html(`<div class="animated-background"></div>`);
    }
}

function hxConfirm(element, messageText) {
    Swal.fire({
        html: messageText,
        icon: "question",
        showCancelButton: true,
        confirmButtonColor: "#008000",
        cancelButtonColor: "#d33",
        confirmButtonText: "Confirm",
        cancelButtonText: "Cancel",
        reverseButtons: true,
    }).then((result) => {
        if (result.isConfirmed) {
            htmx.trigger(element, 'confirmed');
        }
        else {
            element.checked = false
            return false
        }

    });
}

function handleDownloadAndRefresh(event, url) {
    // Use in import_popup.html file
    event.preventDefault();

    // Create a temporary hidden iframe to trigger the download
    const iframe = document.createElement("iframe");
    iframe.style.display = "none";
    iframe.src = url;
    document.body.appendChild(iframe);

    // Refresh the page after a short delay
    setTimeout(function () {
        document.body.removeChild(iframe); // Clean up the iframe
        window.location.reload(); // Refresh the page
    }, 500); // Adjust the delay as needed
}

function toggleCommentButton(e) {
    const $button = $(e).closest("form").find("#commentButton");
    $button.toggle($(e).val().trim() !== "");
}

function updateUserPanelCount(e) {
    var count = $(e)
        .closest(".oh-sticky-table__tr")
        .find(".oh-user-panel").length;
    setTimeout(() => {
        var $permissionCountSpan = $(e)
            .closest(".oh-permission-table--toggle")
            .parent()
            .find(".oh-permission-count");
        var currentText = $permissionCountSpan.text();

        var firstSpaceIndex = currentText.indexOf(" ");
        var textAfterNumber = currentText.slice(firstSpaceIndex + 1);
        var newText = count + " " + textAfterNumber;

        $permissionCountSpan.text(newText);
    }, 100);
}

function enlargeImage(src, $element) {
    $(".enlargeImageContainer").empty();
    var enlargeImageContainer = $element
        .parents()
        .closest("li")
        .find(".enlargeImageContainer");
    enlargeImageContainer.empty();
    style =
        "width:100%; height:90%; box-shadow: 0 10px 10px 0 rgba(0, 0, 0, 0.2), 0 6px 20px 0 rgba(0, 0, 0, 0.2); background:white";
    var enlargedImage = $("<iframe>").attr({ src: src, style: style });
    var name = $("<span>").text(src.split("/").pop().replace(/_/g, " "));
    enlargeImageContainer.append(enlargedImage);
    enlargeImageContainer.append(name);
    setTimeout(function () {
        enlargeImageContainer.show();

        const iframe = document.querySelector("iframe").contentWindow;
        var iframe_document = iframe.document;
        iframe_image = iframe_document.getElementsByTagName("img")[0];
        $(iframe_image).attr("style", "width:100%; height:100%;");
    }, 100);
}

function hideEnlargeImage() {
    var enlargeImageContainer = $(".enlargeImageContainer");
    enlargeImageContainer.empty();
}

function submitForm(elem) {
    $(elem).siblings(".add_more_submit").click();
}

function show_answer(element) {
    const $parentItem = $(element).closest(".oh-faq__item");
    const isShown = $parentItem.hasClass("oh-faq__item--show");

    $(".oh-faq__item--show").removeClass("oh-faq__item--show");

    if (!isShown) {
        $parentItem.addClass("oh-faq__item--show");
    }
}

// var originalConfirm = window.confirm;
// // Override the default confirm function with SweetAlert
// window.confirm = function (message) {
//     var event = window.event || {};
//     event.preventDefault();

//     $("#confirmModalBody").html(message);
//     var submit = false;

//     Swal.fire({
//         text: message,
//         icon: "question",
//         showCancelButton: true,
//         confirmButtonColor: "#008000",
//         cancelButtonColor: "#d33",
//         confirmButtonText: i18nMessages.confirm,
//         cancelButtonText: i18nMessages.cancel,
//     }).then((result) => {
//         if (result.isConfirmed) {
//             var path = event.target["htmx-internal-data"]?.path;
//             var verb = event.target["htmx-internal-data"]?.verb;
//             var hxTarget = handleHtmxTarget(event, path, verb);
//             var hxVals = $(event.target).attr("hx-vals")
//                 ? JSON.parse($(event.target).attr("hx-vals"))
//                 : {};
//             var hxSwap = $(event.target).attr("hx-swap");
//             $(event.target).each(function () {
//                 $.each(this.attributes, function () {
//                     if (
//                         this.specified &&
//                         this.name === "hx-on-htmx-before-request"
//                     ) {
//                         eval(this.value);
//                     }
//                 });
//             });
//             if (event.target.tagName.toLowerCase() === "form") {
//                 if (path && verb) {
//                     // Collect all form values
//                     const formData = new FormData(event.target);
//                     const values = {};
//                     formData.forEach((value, key) => {
//                         values[key] = value;
//                     });

//                     // Merge with hx-vals, if any
//                     Object.assign(values, hxVals);

//                     htmx.ajax(verb.toUpperCase(), path, {
//                         target: hxTarget,
//                         swap: hxSwap,
//                         values: values,
//                     }).then((response) => {
//                         ajaxWithResponseHandler(event);
//                     });
//                 } else {
//                     event.target.submit();  // fallback
//                 }
//             }
//             else if (event.target.tagName.toLowerCase() === "a") {
//                 if (event.target.href) {
//                     window.location.href = event.target.href;
//                 } else {
//                     if (verb === "post") {
//                         htmx.ajax("POST", path, {
//                             target: hxTarget,
//                             swap: hxSwap,
//                             values: hxVals,
//                         }).then((response) => {
//                             ajaxWithResponseHandler(event);
//                         });
//                     } else {
//                         htmx.ajax("GET", path, {
//                             target: hxTarget,
//                             swap: hxSwap,
//                             values: hxVals,
//                         }).then((response) => {
//                             ajaxWithResponseHandler(event);
//                         });
//                     }
//                 }
//             } else {
//                 if (verb === "post") {
//                     htmx.ajax("POST", path, {
//                         target: hxTarget,
//                         swap: hxSwap,
//                         values: hxVals,
//                     }).then((response) => {
//                         ajaxWithResponseHandler(event);
//                     });
//                 } else {
//                     htmx.ajax("GET", path, {
//                         target: hxTarget,
//                         swap: hxSwap,
//                         values: hxVals,
//                     }).then((response) => {
//                         ajaxWithResponseHandler(event);
//                     });
//                 }
//             }
//         }
//     });
// };


function ajaxWithResponseHandler(elm) {
    $(elm).each(function () {
        $.each(this.attributes, function () {
            if (this.specified && this.name === "hx-on-htmx-after-request") {
                eval(this.value);
            }
        });
    });
}

function handleHtmxTarget(elm, path, verb) {
    var targetElement;
    var hxTarget = $(elm).attr("hx-target");
    if (hxTarget) {
        if (hxTarget === "this") {
            targetElement = $(elm);
        } else if (hxTarget.startsWith("closest ")) {
            var selector = hxTarget.replace("closest ", "").trim();
            targetElement = $(elm).closest(selector);
        } else if (hxTarget.startsWith("find ")) {
            var selector = hxTarget.replace("find ", "").trim();
            targetElement = $(elm).find(selector).first();
        } else if (hxTarget === "next") {
            targetElement = $(elm).next();
        } else if (hxTarget.startsWith("next ")) {
            var selector = hxTarget.replace("next ", "").trim();
            targetElement = $(elm).nextAll(selector).first();
        } else if (hxTarget === "previous") {
            targetElement = $(elm).prev();
        } else if (hxTarget.startsWith("previous ")) {
            var selector = hxTarget.replace("previous ", "").trim();
            targetElement = $(elm).prevAll(selector).first();
        } else {
            targetElement = $(hxTarget);
        }
        hxTarget = targetElement.length ? targetElement[0] : null;
    } else if (path && verb) {
        hxTarget = elm;
    }
    return hxTarget;
}

var originalConfirm = window.confirm;
// Override the default confirm function with SweetAlert
window.confirm = function (message) {
    var event = window.event || {};
    event.preventDefault();

    const triggerEl = event.target.closest(
        "form, a, [hx-post], [hx-get], [hx-delete], [hx-put]"
    );
    if (!triggerEl) return;

    Swal.fire({
        text: message,
        icon: "question",
        showCancelButton: true,
        confirmButtonColor: "#008000",
        cancelButtonColor: "#d33",
        confirmButtonText: i18nMessages.confirm,
        cancelButtonText: i18nMessages.cancel,
    }).then((result) => {
        if (result.isConfirmed) {
            // Prevent htmx from re-showing this same confirm dialog when we
            // manually re-issue the request below via htmx.ajax() with
            // source: triggerEl (htmx re-checks hx-confirm on the source elt).
            var hxConfirmAttr = triggerEl.getAttribute("hx-confirm");
            if (hxConfirmAttr !== null) {
                triggerEl.removeAttribute("hx-confirm");
            }

            // Read HTMX data from the trigger element
            var path = triggerEl["htmx-internal-data"]?.path;
            var verb = triggerEl["htmx-internal-data"]?.verb;
            var hxTarget = handleHtmxTarget(triggerEl, path, verb);
            var hxVals = $(triggerEl).attr("hx-vals")
                ? JSON.parse($(triggerEl).attr("hx-vals"))
                : {};
            var hxSwap = $(triggerEl).attr("hx-swap");

            // Evaluate hx-on-htmx-before-request if present
            $(triggerEl).each(function () {
                $.each(this.attributes, function () {
                    if (
                        this.specified &&
                        this.name === "hx-on-htmx-before-request"
                    ) {
                        eval(this.value);
                    }
                });
            });

            // Handle <form>
            if (triggerEl.tagName.toLowerCase() === "form") {
                if (path && verb) {
                    // Collect all form values
                    const formData = new FormData(triggerEl);
                    const values = {};
                    formData.forEach((value, key) => {
                        values[key] = value;
                    });

                    // Merge with hx-vals, if any
                    Object.assign(values, hxVals);

                    htmx.ajax(verb.toUpperCase(), path, {
                        source: triggerEl,
                        target: hxTarget,
                        swap: hxSwap,
                        values: values,
                    }).then((response) => {
                        ajaxWithResponseHandler(triggerEl);
                    });
                } else {
                    triggerEl.submit();
                }

                // Handle <a>
            } else if (triggerEl.tagName.toLowerCase() === "a") {
                const rawHref = triggerEl.getAttribute("href");
                const hasRealHref = rawHref && rawHref !== "#" && !rawHref.startsWith("#");
                if (hasRealHref && !path) {
                    window.location.href = triggerEl.href;
                } else {
                    if (verb === "post") {
                        htmx.ajax("POST", path, {
                            source: triggerEl,
                            target: hxTarget,
                            swap: hxSwap,
                            values: hxVals,
                        }).then((response) => {
                            ajaxWithResponseHandler(triggerEl);
                        });
                    } else {
                        htmx.ajax("GET", path, {
                            source: triggerEl,
                            target: hxTarget,
                            swap: hxSwap,
                            values: hxVals,
                        }).then((response) => {
                            ajaxWithResponseHandler(triggerEl);
                        });
                    }
                }
            } else if (triggerEl.tagName.toLowerCase() === "button") {
                if (verb === "post") {
                    htmx.ajax("POST", path, {
                        source: triggerEl,
                        target: hxTarget,
                        swap: hxSwap,
                        values: hxVals,
                    }).then((response) => {
                        ajaxWithResponseHandler(triggerEl);
                    });
                } else {
                    htmx.ajax("GET", path, {
                        source: triggerEl,
                        target: hxTarget,
                        swap: hxSwap,
                        values: hxVals,
                    }).then((response) => {
                        ajaxWithResponseHandler(triggerEl);
                    });
                }
                // Handle other HTMX triggers
            } else {
                if (verb === "post") {
                    htmx.ajax("POST", path, {
                        source: triggerEl,
                        target: hxTarget,
                        swap: hxSwap,
                        values: hxVals,
                    }).then((response) => {
                        ajaxWithResponseHandler(triggerEl);
                    });
                } else {
                    htmx.ajax("GET", path, {
                        source: triggerEl,
                        target: hxTarget,
                        swap: hxSwap,
                        values: hxVals,
                    }).then((response) => {
                        ajaxWithResponseHandler(triggerEl);
                    });
                }
            }

            if (hxConfirmAttr !== null) {
                triggerEl.setAttribute("hx-confirm", hxConfirmAttr);
            }
        }
    });
};

var excludeIds = "#employeeSearch";
// To exclude more elements, add their IDs (prefixed with '#') or class names (prefixed with '.'), separated by commas to 'excludeIds'.
setTimeout(() => {
    $("[name='search']").not(excludeIds).focus();
}, 100);

$("#close").attr(
    "class",
    "oh-activity-sidebar__header-icon me-2 oh-activity-sidebar__close md hydrated"
);

$("body").on("click", ".select2-search__field", function (e) {
    //When click on Select2 fields in filter form,Auto close issue
    e.stopPropagation();
});

var nav = $("section.oh-wrapper.oh-main__topbar");
nav.after(
    $(
        `
  <div id="filterTagContainerSectionNav" class="oh-titlebar-container__filters mb-2 mt-0 oh-wrapper"></div>
  `
    )
);

$(function () {
    const $wrapper = $('.oh-wrapper-main');
    const sidebarOpen = localStorage.getItem('sidebarOpen');

    if (sidebarOpen === 'false') {
        $wrapper.addClass('oh-wrapper-main--closed');
    } else {
        $wrapper.removeClass('oh-wrapper-main--closed');
    }

    $('#sidebar').on('mouseleave', () => {
        if (localStorage.getItem('sidebarOpen') === 'false') {
            $wrapper.addClass('oh-wrapper-main--closed');
        }
    });
});

$(document).on('click', '.oh-kanban__card-body-collapse', function (e) {
    e.preventDefault();

    var $cardBody = $(this).closest('.oh-kanban__card-body');

    $cardBody.find('.oh-kanban__card-content').toggleClass('oh-kanban__card-content--hide');

    $(this).toggleClass('oh-kanban__card-collapse--down');
});


// Tell the person why a form was not saved (over the form, which stays open).
function showRequestProblem(message) {
    if (window.Swal) {
        Swal.fire({ text: message, icon: "error", confirmButtonText: "OK" });
    } else {
        alert(message);
    }
}

$(document).on("htmx:beforeRequest", function (event, data) {
    var xhr = event.detail.xhr;
    var sender = event.detail.elt;
    var sendsData = event.detail.requestConfig?.verb && event.detail.requestConfig.verb !== "get";
    var formBox = null; // the element the loading placeholder replaces, when the sent form is inside it
    var formNodes = [];
    if (sendsData) {
        // On the request itself: once the placeholder is in place the form is off the page, and
        // htmx's own events no longer reach the document.
        xhr.addEventListener("loadend", function () {
            var failed = xhr.status === 0 || xhr.status >= 400;
            if (!failed) return;
            if (formBox && formBox.isConnected && formBox.querySelector(":scope > .animated-background")) {
                // the same nodes go back, so everything typed is still there
                formBox.replaceChildren(...formNodes);
            } else {
                formBox = null;
            }
            if (xhr.getResponseHeader("X-Upload-Refused")) {
                showRequestProblem(xhr.responseText);
            } else if (formBox) {
                showRequestProblem("This could not be saved. What you typed is still here, please try again.");
            }
        });
    }
    if (
        !Array.from(event.target.getAttributeNames()).some((attr) =>
            attr.startsWith("hx-on")
        )
    ) {
        var response = event.detail.xhr.response;
        var target = $(event.detail.elt.getAttribute("hx-target"));
        var avoid_target_ids = [
            "BiometricDeviceTestFormTarget",
            "reloadMessages",
            "infinite",
            "OtpContainer",
            "attendance-activity-container"
        ];
        var avoid_target_class = ["oh-badge--small"];
        if (
            !target.closest("form").length &&
            !avoid_target_ids.includes(target.attr("id")) &&
            !avoid_target_class.some((cls) => target.hasClass(cls))
        ) {
            if (sendsData && sender.tagName === "FORM" && target[0]?.contains(sender)) {
                formBox = target[0];
                formNodes = Array.from(formBox.childNodes);
                formBox.replaceChildren(); // taken out, not destroyed as .html() would
            }
            target.html(`<div class="animated-background"></div>`);
        }
    }
});

$(document).on("click", ".select2-selection__choice__remove", function (event) {
    if ($('[role="tooltip"]:visible').length) {
        $('[role="tooltip"]').hide();
    }
});

$(document).on("keydown", function (event) {
    // Check if the cursor is not focused on an input field
    var isInputFocused = $(document.activeElement).is(
        "input, textarea, select"
    );

    if (event.keyCode === 27) {
        // Key code 27 for Esc in keypad
        $(".oh-modal--show").removeClass("oh-modal--show");
        $(".oh-activity-sidebar--show").removeClass(
            "oh-activity-sidebar--show"
        );
    }

    if (event.keyCode === 46) {
        // Key code 46 for delete in keypad
        // If there have any objectDetailsModal with oh-modal--show
        // take delete button inside that else take the delete button from navbar Actions
        if (!isInputFocused) {
            var $modal = $(".oh-modal--show");
            var $deleteButton = $modal.length
                ? $modal.find('[data-action="delete"]')
                : $(".oh-dropdown").find('[data-action="delete"]');
            if ($deleteButton.length) {
                $deleteButton.click();
                $deleteButton[0].click();
            }
        }
    } else if (event.keyCode === 107) {
        // Key code for the + key on the numeric keypad
        if (!isInputFocused) {
            // Click the create option from navbar of current page
            $('[data-action="create"]').click();
        }
    } else if (event.keyCode === 39) {
        // Key code for the right arrow key
        if (!isInputFocused) {
            var $modal = $(".oh-modal--show");
            var $nextButton = $modal.length
                ? $modal.find('[data-action="next"]')
                : $('[data-action="next"]'); // Click on the next button in detail view modal
            if ($nextButton.length) {
                $nextButton[0].click();
            }
        }
    } else if (event.keyCode === 37) {
        // Key code for the left arrow key
        if (!isInputFocused) {
            // Click on the previous button in detail view modal
            var $modal = $(".oh-modal--show");
            var $previousButton = $modal.length
                ? $modal.find('[data-action="previous"]')
                : $('[data-action="previous"]');
            if ($previousButton.length) {
                $previousButton[0].click();
            }
        }
    }
});

$(document).on("click", function (event) {
    if (!$(event.target).closest("#enlargeImageContainer").length) {
        hideEnlargeImage();
    }
});

function ensureSummernoteTrailingParagraph($editable) {
    // Summernote's insertOrderedList/insertUnorderedList crash internally
    // (Cannot read properties of null (reading 'nextSibling')) when a
    // list/table is the very last block in the editable area - its DOM-walk
    // has no node to step to. Padding with an empty paragraph after such
    // content keeps a valid "next point" available.
    var last = $editable.children().last();
    if (last.length && /^(UL|OL|TABLE)$/.test(last.prop("tagName"))) {
        $editable.append("<p><br></p>");
    }
}

$(document).on("htmx:afterSwap", function () {
    if ($("[data-summernote]").length > 0) {
        $("[data-summernote]").summernote({
            height: 300,
            codeviewFilter: false,
            codeviewIframeFilter: false,
            dialogsInBody: true,
            callbacks: {
                onInit: function (layoutInfo) {
                    ensureSummernoteTrailingParagraph(layoutInfo.editable);
                },
                onChange: function (contents, $editable) {
                    $('[name="body"]').val(contents);
                    ensureSummernoteTrailingParagraph($editable);
                },
            },
        });
    }
});

function initRecruitmentAIDescriptionButton() {
    // Only the recruitment *create* form (not edit) gets this button - both
    // share the same generic form.html renderer, so the create form's own
    // hx-post URL is the only reliable way to tell them apart from here.
    var $labelRow = $(
        'form[hx-post*="/recruitment/recruitment-create/"] #id_description_parent_div .flex.oh-label[for="id_description"]'
    );
    if (!$labelRow.length || $labelRow.find("#generateDescriptionBtn").length) {
        return;
    }
    $labelRow.css({ "justify-content": "space-between", "align-items": "center", width: "100%" });
    $labelRow.append(
        $(
            '<button type="button" id="generateDescriptionBtn" class="oh-btn oh-btn--light-bkg" style="font-size:12px;padding:3px 10px;"></button>'
        ).html('<ion-icon name="sparkles-outline"></ion-icon> ' + gettext("Generate with AI"))
    );
}
$(document).on("htmx:afterSettle", initRecruitmentAIDescriptionButton);

function applyGeneratedSkills(skills) {
    // skills: [{id, title}, ...] - Skill rows the backend already
    // resolved/created (reusing an existing Skill by title when one
    // matches, so this doesn't create duplicates on re-generate).
    if (!skills || !skills.length) {
        return;
    }
    var $skills = $("#id_skills");
    if (!$skills.length) {
        return;
    }
    skills.forEach(function (skill) {
        if (!$skills.find('option[value="' + skill.id + '"]').length) {
            $skills.append($("<option></option>").attr("value", skill.id).text(skill.title));
        }
    });
    // Keep whatever the recruiter already picked - only add the
    // AI-suggested skills on top rather than replacing the selection.
    // #id_skills is dynamic-create-enabled (see RecruitmentCreationView's
    // dynamic_create_fields), whose option list includes a "" placeholder
    // and a "dynamic_create" sentinel alongside real skill ids - either
    // can end up in .val() and would otherwise get carried into the
    // merged selection, failing validation as an invalid skill on save.
    var existing = ($skills.val() || []).filter(function (id) {
        return id && id !== "dynamic_create";
    });
    var generatedIds = skills.map(function (skill) {
        return String(skill.id);
    });
    var merged = existing.concat(
        generatedIds.filter(function (id) {
            return existing.indexOf(id) === -1;
        })
    );
    $skills.val(merged).trigger("change");
}

$(document).on("click", "#generateDescriptionBtn", function (e) {
    e.preventDefault();
    var $btn = $(this);
    var title = $("#id_title").val().trim();
    if (!title) {
        Swal.fire({
            icon: "warning",
            title: gettext("Job title required"),
            text: gettext("Enter a job title first, then generate a description."),
        });
        return;
    }

    var existingText = $("#id_description")
        .summernote("code")
        .replace(/<[^>]*>/g, "")
        .trim();
    var generate = function () {
        var originalHtml = $btn.html();
        $btn.prop("disabled", true).html(
            '<ion-icon name="sync-outline"></ion-icon> ' + gettext("Generating...")
        );
        $.ajax({
            type: "POST",
            url: "/recruitment/generate-recruitment-description/",
            data: {
                title: title,
                csrfmiddlewaretoken: getCookie("csrftoken"),
            },
            success: function (response) {
                $("#id_description").summernote("code", response.description);
                applyGeneratedSkills(response.skills);
            },
            error: function (xhr) {
                var message =
                    (xhr.responseJSON && xhr.responseJSON.error) ||
                    gettext("Something went wrong while generating the description.");
                Swal.fire({ icon: "error", title: gettext("Failed"), text: message });
            },
            complete: function () {
                $btn.prop("disabled", false).html(originalHtml);
            },
        });
    };

    if (existingText) {
        Swal.fire({
            icon: "warning",
            title: gettext("Replace description?"),
            text: gettext("This will replace the description text you already wrote."),
            showCancelButton: true,
            confirmButtonText: gettext("Replace"),
            cancelButtonText: gettext("Cancel"),
        }).then(function (result) {
            if (result.isConfirmed) {
                generate();
            }
        });
    } else {
        generate();
    }
});

function initSyncSkillsButton() {
    // Unlike "Generate with AI" (description-only, create form only),
    // syncing skills from whatever description already exists is useful
    // on both create and edit - both share the same generic form.html
    // renderer, so both hx-post URLs are matched here.
    var $labelRow = $(
        'form[hx-post*="/recruitment/recruitment-create/"] #id_skills_parent_div .flex.oh-label[for="id_skills"], ' +
            'form[hx-post*="/recruitment/recruitment-update"] #id_skills_parent_div .flex.oh-label[for="id_skills"]'
    );
    if (!$labelRow.length || $labelRow.find("#syncSkillsBtn").length) {
        return;
    }
    $labelRow.css({ "justify-content": "space-between", "align-items": "center", width: "100%" });
    $labelRow.append(
        $(
            '<button type="button" id="syncSkillsBtn" class="oh-btn oh-btn--light-bkg" style="font-size:12px;padding:3px 10px;"></button>'
        ).html('<ion-icon name="sync-outline"></ion-icon> ' + gettext("Sync Skills"))
    );
}
$(document).on("htmx:afterSettle", initSyncSkillsButton);

$(document).on("click", "#syncSkillsBtn", function (e) {
    e.preventDefault();
    var $btn = $(this);
    var descriptionText = $("#id_description")
        .summernote("code")
        .replace(/<[^>]*>/g, "")
        .trim();
    if (!descriptionText) {
        Swal.fire({
            icon: "warning",
            title: gettext("Description required"),
            text: gettext("Write a job description first, then sync skills."),
        });
        return;
    }

    var originalHtml = $btn.html();
    $btn.prop("disabled", true).html(
        '<ion-icon name="sync-outline"></ion-icon> ' +
            gettext("Syncing... (up to 2 min)")
    );
    $.ajax({
        type: "POST",
        url: "/recruitment/sync-recruitment-skills/",
        data: {
            description: descriptionText,
            csrfmiddlewaretoken: getCookie("csrftoken"),
        },
        success: function (response) {
            // Additive, same as applyGeneratedSkills always is - never
            // removes a skill the recruiter already picked, only adds
            // ones the AI found in the description that aren't there yet.
            applyGeneratedSkills(response.skills);
            if (!response.skills || !response.skills.length) {
                Swal.fire({
                    icon: "info",
                    title: gettext("No skills found"),
                    text: gettext(
                        "The AI didn't find any clear skills in this description."
                    ),
                });
            }
        },
        error: function (xhr) {
            var message =
                (xhr.responseJSON && xhr.responseJSON.error) ||
                gettext("Something went wrong while syncing skills.");
            Swal.fire({ icon: "error", title: gettext("Failed"), text: message });
        },
        complete: function () {
            $btn.prop("disabled", false).html(originalHtml);
        },
    });
});

function offboardingUpdateStage($element) {
    submitButton = $element.closest("form").find("input[type=submit]")
    submitButton.click()
}

const ChartTheme = {
    getColors() {
        const isDark = document.body?.classList.contains("dark");
        return {
            tickColor: isDark ? "#dddddd" : "#374151",
            gridColor: isDark ? "rgba(255,255,255,0.06)" : "rgba(55,65,81,0.06)",
        };
    },

    // Call this when building chart options to get pre-filled scale/plugin options
    getThemedOptions() {
        const { tickColor, gridColor } = this.getColors();
        return {
            scales: {
                x: {
                    ticks: { color: tickColor },
                    grid: { color: gridColor },
                },
                y: {
                    ticks: { color: tickColor },
                    grid: { color: gridColor },
                },
            },
            plugins: {
                legend: { labels: { color: tickColor } },
            },
        };
    },

    applyTheme(chart) {
        if (!chart?.options) return;

        const { tickColor, gridColor } = this.getColors();

        // ---- Update scales (if exist)
        if (chart.options.scales) {
            Object.keys(chart.options.scales).forEach((axis) => {
                const scale = chart.options.scales[axis];

                // ticks
                if (scale.ticks) {
                    scale.ticks.color = tickColor;
                }

                // grid
                if (scale.grid) {
                    scale.grid.color = gridColor;
                }

                // title (optional)
                if (scale.title) {
                    scale.title.color = tickColor;
                }
            });
        }

        // ---- Update legend
        if (chart.options.plugins?.legend?.labels) {
            chart.options.plugins.legend.labels.color = tickColor;
        }

        chart.update('none');
    },

    // Register a chart instance to auto-update on dark mode toggle
    // Pass the window key (string) where the chart is stored, e.g. "pendingHoursCanvas"
    observe(chartWindowKey) {

        if (!window._chartThemeObserver) {
            window._chartThemeObserver = new MutationObserver(() => {
                (window._chartThemeRegistry || []).forEach((key) => {
                    if (window[key]) ChartTheme.applyTheme(window[key]);
                });
            });
            window._chartThemeObserver.observe(document.body, {
                attributes: true,
                attributeFilter: ["class"],
            });
        }

        window._chartThemeRegistry = window._chartThemeRegistry || [];
        if (!window._chartThemeRegistry.includes(chartWindowKey)) {
            window._chartThemeRegistry.push(chartWindowKey);
        }
    },
};
