from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.shortcuts import get_object_or_404, redirect, render

from .forms import CustomerForm
from .models import Customer


@login_required
def customer_list(request):
    company = get_object_or_404(request.user.company.__class__, owner=request.user)
    query = request.GET.get("q", "").strip()
    customers = Customer.objects.filter(company=company)
    if query:
        customers = customers.filter(business_name__icontains=query)
    page = Paginator(customers, 10).get_page(request.GET.get("page"))
    return render(request, "customers/list.html", {"page": page, "query": query})


@login_required
def customer_create(request):
    company = get_object_or_404(request.user.company.__class__, owner=request.user)
    if request.method == "POST":
        form = CustomerForm(request.POST)
        if form.is_valid():
            customer = form.save(commit=False)
            customer.company = company
            customer.save()
            return redirect("customers:list")
    else:
        form = CustomerForm()
    return render(request, "customers/form.html", {"form": form})


@login_required
def customer_update(request, pk):
    company = get_object_or_404(request.user.company.__class__, owner=request.user)
    customer = get_object_or_404(Customer, pk=pk, company=company)
    form = CustomerForm(request.POST or None, instance=customer)
    if request.method == "POST" and form.is_valid():
        form.save()
        return redirect("customers:list")
    return render(request, "customers/form.html", {"form": form, "customer": customer})


@login_required
def customer_delete(request, pk):
    company = get_object_or_404(request.user.company.__class__, owner=request.user)
    customer = get_object_or_404(Customer, pk=pk, company=company)
    if request.method == "POST":
        customer.delete()
        return redirect("customers:list")
    return render(request, "customers/confirm_delete.html", {"customer": customer})
